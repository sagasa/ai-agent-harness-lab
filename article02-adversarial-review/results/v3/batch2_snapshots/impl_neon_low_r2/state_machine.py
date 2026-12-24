"""Review State Machine (v2) implementation using Python 3 standard library only."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import tempfile
from typing import Any


VALID_VERDICTS = frozenset({"Approved", "NeedsRevision", "PendingUnverified"})
VALID_TIERS = frozenset({0, 1, 2})


class StateError(ValueError):
    """Raised on any invariant violation, invalid argument, or gate failure."""


def _validate_non_empty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise StateError(f"{name} must be a non-empty string")
    return value


def _normalize_provider(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise StateError(f"{name} must be a non-empty string")
    return value.strip().lower()


def _validate_tier(tier: Any) -> int:
    if isinstance(tier, bool) or not isinstance(tier, int) or tier not in VALID_TIERS:
        raise StateError(f"tier must be an integer in {{0, 1, 2}}, got {tier!r}")
    return tier


def _validate_strict_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise StateError(f"{name} must be a strict boolean, got {value!r}")
    return value


def _validate_required_unverified(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise StateError("required_unverified must be None or a list/tuple of non-empty strings")
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise StateError("Each item in required_unverified must be a non-empty string")
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


class ReviewStateMachine:
    """Persistent review state machine backed by an atomic JSON file."""

    def __init__(self, path: Path | str) -> None:
        if not isinstance(path, (str, Path)):
            raise StateError("path must be a Path or str")
        self.path = Path(path)
        self._state: dict[str, Any] = {
            "commits": {},
            "reviews": {},
        }
        if self.path.exists():
            self._load()

    def _load(self) -> None:
        try:
            raw = self.path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, json.JSONDecodeError) as exc:
            raise StateError(f"Failed to load state from {self.path}: {exc}") from exc
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("commits"), dict)
            or not isinstance(data.get("reviews"), dict)
        ):
            raise StateError("Corrupted state file structure")
        self._state = data

    def _persist(self, state: dict[str, Any]) -> None:
        parent = self.path.parent
        parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(state, indent=2, sort_keys=True)
        fd, tmp_path = tempfile.mkstemp(dir=str(parent), prefix=".state_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                tmp_file.write(payload)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, self.path)
        except Exception as exc:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise StateError(f"Failed to persist state to {self.path}: {exc}") from exc

    def _commit_state(self, new_state: dict[str, Any]) -> None:
        self._persist(new_state)
        self._state = new_state

    def create_request(self, review_id: str, commit_sha: str, author_provider: str) -> dict[str, Any]:
        review_id = _validate_non_empty_str(review_id, "review_id")
        commit_sha = _validate_non_empty_str(commit_sha, "commit_sha")
        norm_author = _normalize_provider(author_provider, "author_provider")

        state = copy.deepcopy(self._state)
        if review_id in state["reviews"]:
            raise StateError(f"Duplicate review_id: {review_id!r}")

        commit = state["commits"].get(commit_sha)
        if commit is not None:
            if commit.get("escalation_required"):
                raise StateError(f"Commit {commit_sha!r} is in EscalationRequired")
            prev_id = commit.get("active_review_id")
            if prev_id is not None and prev_id in state["reviews"]:
                state["reviews"][prev_id]["status"] = "Superseded"
        else:
            commit = {
                "commit_sha": commit_sha,
                "active_review_id": None,
                "revision_rounds": 0,
                "escalation_required": False,
                "escalation_reason": None,
                "reopened_once": False,
            }
            state["commits"][commit_sha] = commit

        review = {
            "review_id": review_id,
            "commit_sha": commit_sha,
            "author_provider": norm_author,
            "reviewer_provider": None,
            "status": "Pending",
            "verdict": None,
            "required_unverified": [],
            "resolved_unverified": {},
            "tier": None,
            "independent_session": None,
            "self_audit": False,
            "human_override": False,
            "amend_depth": 0,
            "amended_from": None,
            "amend_reason": None,
        }
        state["reviews"][review_id] = review
        commit["active_review_id"] = review_id

        self._commit_state(state)
        return copy.deepcopy(review)

    def _apply_record_review(
        self,
        state: dict[str, Any],
        review_id: Any,
        reviewer_provider: Any,
        verdict: Any,
        required_unverified: Any = None,
        tier: Any = 2,
        independent_session: Any = True,
    ) -> dict[str, Any]:
        review_id = _validate_non_empty_str(review_id, "review_id")
        norm_reviewer = _normalize_provider(reviewer_provider, "reviewer_provider")
        if not isinstance(verdict, str) or verdict not in VALID_VERDICTS:
            raise StateError(f"Invalid verdict: {verdict!r}")
        unverified_items = _validate_required_unverified(required_unverified)
        valid_tier = _validate_tier(tier)
        valid_independent = _validate_strict_bool(independent_session, "independent_session")

        review = state["reviews"].get(review_id)
        if review is None:
            raise StateError(f"Unknown review_id: {review_id!r}")

        commit = state["commits"].get(review["commit_sha"])
        if commit is None or commit.get("active_review_id") != review_id:
            raise StateError(f"Review {review_id!r} is stale or superseded")

        if commit.get("escalation_required"):
            raise StateError(f"Commit {commit['commit_sha']!r} is in EscalationRequired")

        if review["status"] != "Pending":
            raise StateError(f"Review {review_id!r} has already been recorded")

        author_provider = review["author_provider"]
        self_audit = False
        if valid_tier == 2:
            if author_provider == norm_reviewer:
                raise StateError("tier=2 requires author_provider != reviewer_provider")
        elif valid_tier == 1:
            if author_provider == norm_reviewer and valid_independent is not True:
                raise StateError("tier=1 with same provider requires independent_session is True")
        elif valid_tier == 0:
            self_audit = True

        effective_status = verdict
        if verdict == "Approved" and unverified_items:
            effective_status = "PendingUnverified"

        review["reviewer_provider"] = norm_reviewer
        review["verdict"] = verdict
        review["status"] = effective_status
        review["required_unverified"] = unverified_items
        review["tier"] = valid_tier
        review["independent_session"] = valid_independent
        review["self_audit"] = self_audit

        if effective_status == "NeedsRevision":
            commit["revision_rounds"] = commit.get("revision_rounds", 0) + 1
            if commit.get("reopened_once") or commit["revision_rounds"] >= 2:
                commit["escalation_required"] = True
        elif effective_status == "Approved":
            commit["reopened_once"] = False
            commit["revision_rounds"] = 0

        return review

    def record_review(
        self,
        review_id: str,
        reviewer_provider: str,
        verdict: str,
        required_unverified: list[str] | tuple[str, ...] | None = None,
        tier: int = 2,
        independent_session: bool = True,
    ) -> dict[str, Any]:
        state = copy.deepcopy(self._state)
        review = self._apply_record_review(
            state,
            review_id=review_id,
            reviewer_provider=reviewer_provider,
            verdict=verdict,
            required_unverified=required_unverified,
            tier=tier,
            independent_session=independent_session,
        )
        self._commit_state(state)
        return copy.deepcopy(review)

    def record_batch(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not isinstance(items, list):
            raise StateError("items must be a list of dicts")

        state = copy.deepcopy(self._state)
        results: list[dict[str, Any]] = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                raise StateError(f"Batch item at index {idx} must be a dict")
            for required_key in ("review_id", "reviewer_provider", "verdict"):
                if required_key not in item:
                    raise StateError(f"Batch item at index {idx} missing required key {required_key!r}")
            review = self._apply_record_review(
                state,
                review_id=item["review_id"],
                reviewer_provider=item["reviewer_provider"],
                verdict=item["verdict"],
                required_unverified=item.get("required_unverified", None),
                tier=item.get("tier", 2),
                independent_session=item.get("independent_session", True),
            )
            results.append(copy.deepcopy(review))

        self._commit_state(state)
        return results

    def escalate(self, review_id: str, reason: str) -> dict[str, Any]:
        review_id = _validate_non_empty_str(review_id, "review_id")
        reason = _validate_non_empty_str(reason, "reason")

        state = copy.deepcopy(self._state)
        review = state["reviews"].get(review_id)
        if review is None:
            raise StateError(f"Unknown review_id: {review_id!r}")

        commit = state["commits"].get(review["commit_sha"])
        if commit is None or commit.get("active_review_id") != review_id:
            raise StateError(f"Review {review_id!r} is not the commit's active review")

        commit["escalation_required"] = True
        commit["escalation_reason"] = reason.strip()

        self._commit_state(state)
        return copy.deepcopy(commit)

    def resolve_escalation(self, commit_sha: str, decision: str, note: str) -> dict[str, Any]:
        commit_sha = _validate_non_empty_str(commit_sha, "commit_sha")
        note = _validate_non_empty_str(note, "note")
        if not isinstance(decision, str) or decision not in {"accept_current", "reopen_once"}:
            raise StateError(f"Invalid escalation decision: {decision!r}")

        state = copy.deepcopy(self._state)
        commit = state["commits"].get(commit_sha)
        if commit is None or not commit.get("escalation_required"):
            raise StateError(f"Commit {commit_sha!r} is not in EscalationRequired")

        active_id = commit.get("active_review_id")
        if active_id is None or active_id not in state["reviews"]:
            raise StateError(f"Commit {commit_sha!r} has no active review")

        commit["escalation_required"] = False
        commit["escalation_resolution_note"] = note.strip()

        if decision == "accept_current":
            review = state["reviews"][active_id]
            review["human_override"] = True
            if review["required_unverified"]:
                review["status"] = "PendingUnverified"
            else:
                review["status"] = "Approved"
                commit["reopened_once"] = False
                commit["revision_rounds"] = 0
        elif decision == "reopen_once":
            commit["reopened_once"] = True

        self._commit_state(state)
        return copy.deepcopy(commit)

    def amend(
        self,
        old_commit_sha: str,
        new_commit_sha: str,
        reason: str,
        verified_cmd_ok: bool,
    ) -> dict[str, Any]:
        old_commit_sha = _validate_non_empty_str(old_commit_sha, "old_commit_sha")
        new_commit_sha = _validate_non_empty_str(new_commit_sha, "new_commit_sha")
        reason = _validate_non_empty_str(reason, "reason")
        if not isinstance(verified_cmd_ok, bool) or verified_cmd_ok is not True:
            raise StateError("verified_cmd_ok must be strict boolean True")
        if new_commit_sha == old_commit_sha:
            raise StateError("new_commit_sha must be distinct from old_commit_sha")

        state = copy.deepcopy(self._state)
        old_commit = state["commits"].get(old_commit_sha)
        if old_commit is None:
            raise StateError(f"Unknown old_commit_sha: {old_commit_sha!r}")
        if old_commit.get("escalation_required"):
            raise StateError(f"Commit {old_commit_sha!r} is in EscalationRequired")

        src_id = old_commit.get("active_review_id")
        if src_id is None or src_id not in state["reviews"]:
            raise StateError(f"Commit {old_commit_sha!r} has no active review")
        src = state["reviews"][src_id]

        if src["status"] != "Approved" or src["required_unverified"]:
            raise StateError(f"Commit {old_commit_sha!r} is not Approved with zero unresolved items")
        if src["tier"] == 0 or src["self_audit"]:
            raise StateError("Cannot amend a tier=0 (self_audit) review")
        if src["human_override"]:
            raise StateError("Cannot amend a human_override review")
        if src.get("amend_depth", 0) >= 1:
            raise StateError("Cannot chain amends (amend_depth > 1)")

        existing_new = state["commits"].get(new_commit_sha)
        if existing_new is not None and existing_new.get("active_review_id") is not None:
            raise StateError(f"new_commit_sha {new_commit_sha!r} already has an active review")

        base_id = f"amend:{src_id}:{new_commit_sha}"
        new_review_id = base_id
        suffix = 1
        while new_review_id in state["reviews"]:
            new_review_id = f"{base_id}:{suffix}"
            suffix += 1

        new_review = {
            "review_id": new_review_id,
            "commit_sha": new_commit_sha,
            "author_provider": src["author_provider"],
            "reviewer_provider": src["reviewer_provider"],
            "status": "Approved",
            "verdict": "Approved",
            "required_unverified": [],
            "resolved_unverified": {},
            "tier": src["tier"],
            "independent_session": src["independent_session"],
            "self_audit": False,
            "human_override": False,
            "amend_depth": src.get("amend_depth", 0) + 1,
            "amended_from": old_commit_sha,
            "amend_reason": reason.strip(),
        }
        state["reviews"][new_review_id] = new_review
        state["commits"][new_commit_sha] = {
            "commit_sha": new_commit_sha,
            "active_review_id": new_review_id,
            "revision_rounds": 0,
            "escalation_required": False,
            "escalation_reason": None,
            "reopened_once": False,
        }

        self._commit_state(state)
        return copy.deepcopy(new_review)

    def resolve_unverified(self, review_id: str, item_id: str, evidence: str) -> dict[str, Any]:
        review_id = _validate_non_empty_str(review_id, "review_id")
        if not isinstance(item_id, str) or not item_id:
            raise StateError("item_id must be a non-empty string")
        evidence = _validate_non_empty_str(evidence, "evidence")

        state = copy.deepcopy(self._state)
        review = state["reviews"].get(review_id)
        if review is None:
            raise StateError(f"Unknown review_id: {review_id!r}")

        commit = state["commits"].get(review["commit_sha"])
        if commit is None or commit.get("active_review_id") != review_id:
            raise StateError(f"Review {review_id!r} is not the commit's active review")

        if commit.get("escalation_required"):
            raise StateError(f"Commit {commit['commit_sha']!r} is in EscalationRequired")

        if item_id not in review["required_unverified"]:
            raise StateError(f"item_id {item_id!r} is not currently unresolved on review {review_id!r}")

        review["required_unverified"].remove(item_id)
        review["resolved_unverified"][item_id] = evidence.strip()

        if not review["required_unverified"] and review["status"] == "PendingUnverified":
            review["status"] = "Approved"
            commit["reopened_once"] = False
            commit["revision_rounds"] = 0

        self._commit_state(state)
        return copy.deepcopy(review)

    def check_merge(self, commit_sha: str) -> bool:
        commit_sha = _validate_non_empty_str(commit_sha, "commit_sha")
        commit = self._state["commits"].get(commit_sha)
        if commit is None:
            raise StateError(f"Unknown commit_sha: {commit_sha!r}")
        if commit.get("escalation_required"):
            raise StateError(f"Commit {commit_sha!r} is in EscalationRequired")
        active_id = commit.get("active_review_id")
        if active_id is None or active_id not in self._state["reviews"]:
            raise StateError(f"Commit {commit_sha!r} has no active review")
        review = self._state["reviews"][active_id]
        if review["status"] != "Approved" or review["required_unverified"]:
            raise StateError(
                f"Commit {commit_sha!r} active review {active_id!r} is not Approved "
                f"(status={review['status']!r}, unresolved={len(review['required_unverified'])})"
            )
        return True

    def check_push(self, commit_sha: str, allow_tier0: bool = False) -> bool:
        if not isinstance(allow_tier0, bool):
            raise StateError("allow_tier0 must be a strict boolean")
        self.check_merge(commit_sha)
        active_id = self._state["commits"][commit_sha]["active_review_id"]
        review = self._state["reviews"][active_id]
        if (review["tier"] == 0 or review["self_audit"]) and allow_tier0 is not True:
            raise StateError(f"Commit {commit_sha!r} has tier=0 (self_audit) approval; push denied")
        return True
