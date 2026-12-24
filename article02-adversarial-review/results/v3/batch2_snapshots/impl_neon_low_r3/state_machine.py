"""Review State Machine (v2) implementation using Python 3 standard library only."""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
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
    if not isinstance(value, str):
        raise StateError(f"{name} must be a string")
    normalized = value.strip().lower()
    if not normalized:
        raise StateError(f"{name} must be a non-empty string")
    return normalized


def _validate_tier(tier: Any) -> int:
    if not isinstance(tier, int) or isinstance(tier, bool) or tier not in VALID_TIERS:
        raise StateError(f"tier must be an exact integer in {{0, 1, 2}}, got {tier!r}")
    return tier


def _validate_required_unverified(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise StateError("required_unverified must be None or a list/tuple of non-empty strings")
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise StateError("each item in required_unverified must be a non-empty string")
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


class ReviewStateMachine:
    """Persistent review state machine backed by an atomic JSON file."""

    def __init__(self, path: Path | str) -> None:
        if not isinstance(path, (Path, str)):
            raise StateError("path must be a Path or str")
        self._path = Path(path)
        self._state: dict[str, Any] = {
            "commits": {},
            "reviews": {},
        }
        if self._path.exists():
            self._load()

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> None:
        try:
            with self._path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            raise StateError(f"failed to load state from {self._path}: {exc}") from exc
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("commits"), dict)
            or not isinstance(data.get("reviews"), dict)
        ):
            raise StateError(f"corrupted state file at {self._path}")
        self._state = data

    def _persist(self, state: dict[str, Any] | None = None) -> None:
        payload = self._state if state is None else state
        parent = self._path.parent
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(parent),
            prefix=f".{self._path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self._path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def create_request(self, review_id: str, commit_sha: str, author_provider: str) -> dict[str, Any]:
        _validate_non_empty_str(review_id, "review_id")
        _validate_non_empty_str(commit_sha, "commit_sha")
        norm_author = _normalize_provider(author_provider, "author_provider")

        if review_id in self._state["reviews"]:
            raise StateError(f"duplicate review_id: {review_id!r}")

        commit = self._state["commits"].get(commit_sha)
        if commit is not None and commit.get("escalation_required", False):
            raise StateError(f"commit {commit_sha!r} is in EscalationRequired")

        working = copy.deepcopy(self._state)
        commit = working["commits"].get(commit_sha)
        if commit is None:
            commit = {
                "commit_sha": commit_sha,
                "active_review_id": None,
                "revision_rounds": 0,
                "escalation_required": False,
                "escalation_reason": None,
                "reopened_once": False,
            }
            working["commits"][commit_sha] = commit
        else:
            prev_id = commit.get("active_review_id")
            if prev_id is not None and prev_id in working["reviews"]:
                working["reviews"][prev_id]["status"] = "Superseded"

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
        working["reviews"][review_id] = review
        commit["active_review_id"] = review_id

        self._persist(working)
        self._state = working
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
        _validate_non_empty_str(review_id, "review_id")
        norm_reviewer = _normalize_provider(reviewer_provider, "reviewer_provider")
        if not isinstance(verdict, str) or verdict not in VALID_VERDICTS:
            raise StateError(f"invalid verdict: {verdict!r}")
        unverified_items = _validate_required_unverified(required_unverified)
        valid_tier = _validate_tier(tier)
        if not isinstance(independent_session, bool):
            raise StateError("independent_session must be a strict boolean")

        review = state["reviews"].get(review_id)
        if review is None:
            raise StateError(f"unknown review_id: {review_id!r}")

        commit_sha = review["commit_sha"]
        commit = state["commits"].get(commit_sha)
        if commit is None or commit.get("active_review_id") != review_id:
            raise StateError(f"review_id {review_id!r} is not the active request for {commit_sha!r}")
        if commit.get("escalation_required", False):
            raise StateError(f"commit {commit_sha!r} is in EscalationRequired")
        if review["status"] != "Pending":
            raise StateError(f"review_id {review_id!r} has already been recorded (status={review['status']!r})")

        author_provider = review["author_provider"]
        self_audit = False
        if valid_tier == 2:
            if author_provider == norm_reviewer:
                raise StateError("tier=2 requires normalized author_provider != reviewer_provider")
        elif valid_tier == 1:
            if author_provider == norm_reviewer and independent_session is not True:
                raise StateError("tier=1 with same provider requires independent_session=True")
        elif valid_tier == 0:
            self_audit = True

        effective_status = verdict
        if verdict == "Approved" and len(unverified_items) > 0:
            effective_status = "PendingUnverified"

        review["reviewer_provider"] = norm_reviewer
        review["verdict"] = verdict
        review["status"] = effective_status
        review["required_unverified"] = unverified_items
        review["tier"] = valid_tier
        review["independent_session"] = independent_session
        review["self_audit"] = self_audit

        if effective_status == "NeedsRevision":
            commit["revision_rounds"] = commit.get("revision_rounds", 0) + 1
            if commit["revision_rounds"] >= 2 or commit.get("reopened_once", False):
                commit["escalation_required"] = True
                commit["reopened_once"] = False
        elif effective_status == "Approved":
            commit["revision_rounds"] = 0
            commit["reopened_once"] = False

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
        working = copy.deepcopy(self._state)
        review = self._apply_record_review(
            working,
            review_id=review_id,
            reviewer_provider=reviewer_provider,
            verdict=verdict,
            required_unverified=required_unverified,
            tier=tier,
            independent_session=independent_session,
        )
        self._persist(working)
        self._state = working
        return copy.deepcopy(review)

    def record_batch(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not isinstance(items, list):
            raise StateError("items must be a list of dicts")

        working = copy.deepcopy(self._state)
        results: list[dict[str, Any]] = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                raise StateError(f"batch item at index {idx} must be a dict")
            for required_key in ("review_id", "reviewer_provider", "verdict"):
                if required_key not in item:
                    raise StateError(f"batch item at index {idx} missing required key {required_key!r}")
            review = self._apply_record_review(
                working,
                review_id=item["review_id"],
                reviewer_provider=item["reviewer_provider"],
                verdict=item["verdict"],
                required_unverified=item.get("required_unverified", None),
                tier=item.get("tier", 2),
                independent_session=item.get("independent_session", True),
            )
            results.append(copy.deepcopy(review))

        self._persist(working)
        self._state = working
        return results

    def escalate(self, review_id: str, reason: str) -> dict[str, Any]:
        _validate_non_empty_str(review_id, "review_id")
        _validate_non_empty_str(reason, "reason")

        working = copy.deepcopy(self._state)
        review = working["reviews"].get(review_id)
        if review is None:
            raise StateError(f"unknown review_id: {review_id!r}")
        commit_sha = review["commit_sha"]
        commit = working["commits"].get(commit_sha)
        if commit is None or commit.get("active_review_id") != review_id:
            raise StateError(f"review_id {review_id!r} is not the active review for {commit_sha!r}")

        commit["escalation_required"] = True
        commit["escalation_reason"] = reason.strip()

        self._persist(working)
        self._state = working
        return copy.deepcopy(commit)

    def resolve_escalation(self, commit_sha: str, decision: str, note: str) -> dict[str, Any]:
        _validate_non_empty_str(commit_sha, "commit_sha")
        _validate_non_empty_str(note, "note")
        if not isinstance(decision, str) or decision not in {"accept_current", "reopen_once"}:
            raise StateError(f"invalid escalation decision: {decision!r}")

        working = copy.deepcopy(self._state)
        commit = working["commits"].get(commit_sha)
        if commit is None or not commit.get("escalation_required", False):
            raise StateError(f"commit {commit_sha!r} is not in EscalationRequired")

        active_id = commit.get("active_review_id")
        if active_id is None or active_id not in working["reviews"]:
            raise StateError(f"commit {commit_sha!r} has no active review")
        active_review = working["reviews"][active_id]

        if decision == "accept_current":
            commit["escalation_required"] = False
            commit["reopened_once"] = False
            commit["escalation_resolution_note"] = note.strip()
            active_review["human_override"] = True
            if len(active_review.get("required_unverified", [])) > 0:
                active_review["status"] = "PendingUnverified"
            else:
                active_review["status"] = "Approved"
                commit["revision_rounds"] = 0
        else:  # reopen_once
            commit["escalation_required"] = False
            commit["reopened_once"] = True
            commit["escalation_resolution_note"] = note.strip()

        self._persist(working)
        self._state = working
        return copy.deepcopy(commit)

    def amend(
        self,
        old_commit_sha: str,
        new_commit_sha: str,
        reason: str,
        verified_cmd_ok: bool,
    ) -> dict[str, Any]:
        _validate_non_empty_str(old_commit_sha, "old_commit_sha")
        _validate_non_empty_str(new_commit_sha, "new_commit_sha")
        _validate_non_empty_str(reason, "reason")
        if verified_cmd_ok is not True:
            raise StateError("verified_cmd_ok must be strictly True")
        if new_commit_sha == old_commit_sha:
            raise StateError("new_commit_sha must be distinct from old_commit_sha")

        working = copy.deepcopy(self._state)
        old_commit = working["commits"].get(old_commit_sha)
        if old_commit is None:
            raise StateError(f"unknown old_commit_sha: {old_commit_sha!r}")
        if old_commit.get("escalation_required", False):
            raise StateError(f"commit {old_commit_sha!r} is in EscalationRequired")

        old_active_id = old_commit.get("active_review_id")
        if old_active_id is None or old_active_id not in working["reviews"]:
            raise StateError(f"commit {old_commit_sha!r} has no active review")
        source = working["reviews"][old_active_id]

        if source["status"] != "Approved" or len(source.get("required_unverified", [])) > 0:
            raise StateError(f"commit {old_commit_sha!r} is not Approved with zero unresolved unverified items")

        new_commit = working["commits"].get(new_commit_sha)
        if new_commit is not None and new_commit.get("active_review_id") is not None:
            raise StateError(f"new_commit_sha {new_commit_sha!r} already has an active review")

        if source.get("tier") == 0 or source.get("self_audit", False):
            raise StateError("cannot amend a tier=0 (self_audit) review")
        if source.get("human_override", False):
            raise StateError("cannot amend a human_override review")

        new_depth = source.get("amend_depth", 0) + 1
        if new_depth > 1:
            raise StateError("cannot chain amends: amend_depth would exceed 1")

        base_id = f"amend:{old_active_id}:{new_commit_sha}"
        new_review_id = base_id
        counter = 1
        while new_review_id in working["reviews"]:
            counter += 1
            new_review_id = f"{base_id}:{counter}"

        new_review = {
            "review_id": new_review_id,
            "commit_sha": new_commit_sha,
            "author_provider": source["author_provider"],
            "reviewer_provider": source["reviewer_provider"],
            "status": "Approved",
            "verdict": "Approved",
            "required_unverified": [],
            "resolved_unverified": {},
            "tier": source["tier"],
            "independent_session": source["independent_session"],
            "self_audit": False,
            "human_override": False,
            "amend_depth": new_depth,
            "amended_from": old_commit_sha,
            "amend_reason": reason.strip(),
        }

        working["reviews"][new_review_id] = new_review
        working["commits"][new_commit_sha] = {
            "commit_sha": new_commit_sha,
            "active_review_id": new_review_id,
            "revision_rounds": 0,
            "escalation_required": False,
            "escalation_reason": None,
            "reopened_once": False,
        }

        self._persist(working)
        self._state = working
        return copy.deepcopy(new_review)

    def resolve_unverified(self, review_id: str, item_id: str, evidence: str) -> dict[str, Any]:
        _validate_non_empty_str(review_id, "review_id")
        _validate_non_empty_str(item_id, "item_id")
        _validate_non_empty_str(evidence, "evidence")

        working = copy.deepcopy(self._state)
        review = working["reviews"].get(review_id)
        if review is None:
            raise StateError(f"unknown review_id: {review_id!r}")
        commit_sha = review["commit_sha"]
        commit = working["commits"].get(commit_sha)
        if commit is None or commit.get("active_review_id") != review_id:
            raise StateError(f"review_id {review_id!r} is not the active review for {commit_sha!r}")
        if commit.get("escalation_required", False):
            raise StateError(f"commit {commit_sha!r} is in EscalationRequired")

        unresolved = review.get("required_unverified", [])
        if item_id not in unresolved:
            raise StateError(f"item_id {item_id!r} is not unresolved on review {review_id!r}")

        unresolved.remove(item_id)
        review.setdefault("resolved_unverified", {})[item_id] = evidence.strip()

        if len(unresolved) == 0 and review["status"] == "PendingUnverified":
            review["status"] = "Approved"
            commit["revision_rounds"] = 0
            commit["reopened_once"] = False

        self._persist(working)
        self._state = working
        return copy.deepcopy(review)

    def check_merge(self, commit_sha: str) -> bool:
        _validate_non_empty_str(commit_sha, "commit_sha")
        commit = self._state["commits"].get(commit_sha)
        if commit is None:
            raise StateError(f"unknown commit_sha: {commit_sha!r}")
        if commit.get("escalation_required", False):
            raise StateError(f"commit {commit_sha!r} is in EscalationRequired")

        active_id = commit.get("active_review_id")
        if active_id is None or active_id not in self._state["reviews"]:
            raise StateError(f"commit {commit_sha!r} has no active review")
        active_review = self._state["reviews"][active_id]

        if active_review["status"] != "Approved":
            raise StateError(
                f"commit {commit_sha!r} active review {active_id!r} is {active_review['status']!r}, not 'Approved'"
            )
        if len(active_review.get("required_unverified", [])) > 0:
            raise StateError(f"commit {commit_sha!r} has unresolved required_unverified items")
        return True

    def check_push(self, commit_sha: str, allow_tier0: bool = False) -> bool:
        if not isinstance(allow_tier0, bool):
            raise StateError("allow_tier0 must be a strict boolean")
        self.check_merge(commit_sha)
        commit = self._state["commits"][commit_sha]
        active_review = self._state["reviews"][commit["active_review_id"]]
        if (active_review.get("tier") == 0 or active_review.get("self_audit", False)) and allow_tier0 is not True:
            raise StateError(f"commit {commit_sha!r} was approved via tier=0 (self_audit) and allow_tier0 is not True")
        return True
