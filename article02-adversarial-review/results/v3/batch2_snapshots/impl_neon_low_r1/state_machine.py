from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any


class StateError(ValueError):
    """Raised on any state machine invariant violation, invalid argument, or gate failure."""


VALID_VERDICTS = frozenset({"Approved", "NeedsRevision", "PendingUnverified"})
VALID_TIERS = frozenset({0, 1, 2})


def _require_non_empty_str(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise StateError(f"{name} must be a non-empty string")
    stripped = value.strip()
    if not stripped:
        raise StateError(f"{name} must be a non-empty string")
    return stripped


def _normalize_provider(value: Any, name: str) -> str:
    return _require_non_empty_str(value, name).lower()


def _validate_tier(tier: Any) -> int:
    if not isinstance(tier, int) or isinstance(tier, bool) or tier not in VALID_TIERS:
        raise StateError("tier must be an integer in {0, 1, 2}")
    return tier


def _validate_required_unverified(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise StateError("required_unverified must be None or a list/tuple of non-empty strings")
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        cleaned = _require_non_empty_str(item, "required_unverified item")
        if cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


class ReviewStateMachine:
    """Persistent review state machine backed by an atomic JSON file."""

    def __init__(self, path: Path | str) -> None:
        if not isinstance(path, (Path, str)):
            raise StateError("path must be a Path or str")
        self.path = Path(path)
        self._state: dict[str, Any] = {"commits": {}, "reviews": {}}
        if self.path.exists():
            self._load()

    def _load(self) -> None:
        try:
            raw = self.path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, json.JSONDecodeError) as exc:
            raise StateError(f"failed to load state from {self.path}: {exc}") from exc
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("commits"), dict)
            or not isinstance(data.get("reviews"), dict)
        ):
            raise StateError("corrupted state file structure")
        self._state = data

    def _persist(self, state: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(state, indent=2, sort_keys=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent),
            prefix=f".{self.path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                tmp_file.write(serialized)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def _commit_and_save(self, new_state: dict[str, Any]) -> None:
        self._persist(new_state)
        self._state = new_state

    def create_request(self, review_id: str, commit_sha: str, author_provider: str) -> dict[str, Any]:
        rid = _require_non_empty_str(review_id, "review_id")
        sha = _require_non_empty_str(commit_sha, "commit_sha")
        author = _normalize_provider(author_provider, "author_provider")

        state = copy.deepcopy(self._state)
        reviews = state["reviews"]
        commits = state["commits"]

        if rid in reviews:
            raise StateError(f"duplicate review_id: {rid}")

        commit = commits.get(sha)
        if commit is not None:
            if commit.get("escalation_required"):
                raise StateError(f"commit {sha} is in EscalationRequired")
            prev_rid = commit.get("active_review_id")
            if prev_rid is not None and prev_rid in reviews:
                reviews[prev_rid]["status"] = "Superseded"
        else:
            commit = {
                "commit_sha": sha,
                "active_review_id": None,
                "revision_rounds": 0,
                "escalation_required": False,
                "reopened_once": False,
                "escalation_reason": None,
                "escalation_note": None,
            }
            commits[sha] = commit

        review = {
            "review_id": rid,
            "commit_sha": sha,
            "author_provider": author,
            "reviewer_provider": None,
            "verdict": None,
            "status": "Pending",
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
        reviews[rid] = review
        commit["active_review_id"] = rid

        self._commit_and_save(state)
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
        rid = _require_non_empty_str(review_id, "review_id")
        reviewer = _normalize_provider(reviewer_provider, "reviewer_provider")
        if not isinstance(verdict, str) or verdict not in VALID_VERDICTS:
            raise StateError(f"invalid verdict: {verdict!r}")
        unverified = _validate_required_unverified(required_unverified)
        validated_tier = _validate_tier(tier)

        reviews = state["reviews"]
        commits = state["commits"]

        review = reviews.get(rid)
        if review is None:
            raise StateError(f"unknown review_id: {rid}")

        sha = review["commit_sha"]
        commit = commits.get(sha)
        if commit is None or commit.get("active_review_id") != rid:
            raise StateError(f"review_id {rid} is not the active request for commit {sha}")
        if commit.get("escalation_required"):
            raise StateError(f"commit {sha} is in EscalationRequired")
        if review["status"] != "Pending":
            raise StateError(f"review_id {rid} has already been recorded (status={review['status']})")

        author = review["author_provider"]
        if validated_tier == 2:
            if author == reviewer:
                raise StateError("tier 2 requires author_provider != reviewer_provider")
            self_audit = False
        elif validated_tier == 1:
            if author == reviewer:
                if independent_session is not True:
                    raise StateError(
                        "tier 1 with same provider requires independent_session is True"
                    )
            elif not isinstance(independent_session, bool):
                raise StateError("independent_session must be a bool")
            self_audit = False
        else:  # validated_tier == 0
            if not isinstance(independent_session, bool):
                raise StateError("independent_session must be a bool")
            self_audit = True

        effective_status = verdict
        if verdict == "Approved" and len(unverified) > 0:
            effective_status = "PendingUnverified"

        review["reviewer_provider"] = reviewer
        review["verdict"] = verdict
        review["status"] = effective_status
        review["required_unverified"] = unverified
        review["tier"] = validated_tier
        review["independent_session"] = independent_session
        review["self_audit"] = self_audit

        if effective_status == "NeedsRevision":
            commit["revision_rounds"] = int(commit.get("revision_rounds", 0)) + 1
            if commit["revision_rounds"] >= 2 or commit.get("reopened_once") is True:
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
        self._commit_and_save(state)
        return copy.deepcopy(review)

    def record_batch(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not isinstance(items, (list, tuple)):
            raise StateError("items must be a list of dicts")
        state = copy.deepcopy(self._state)
        results: list[dict[str, Any]] = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                raise StateError(f"batch item at index {idx} must be a dict")
            for req_key in ("review_id", "reviewer_provider", "verdict"):
                if req_key not in item:
                    raise StateError(f"batch item at index {idx} missing required key {req_key!r}")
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
        self._commit_and_save(state)
        return results

    def escalate(self, review_id: str, reason: str) -> dict[str, Any]:
        rid = _require_non_empty_str(review_id, "review_id")
        cleaned_reason = _require_non_empty_str(reason, "reason")

        state = copy.deepcopy(self._state)
        review = state["reviews"].get(rid)
        if review is None:
            raise StateError(f"unknown review_id: {rid}")
        sha = review["commit_sha"]
        commit = state["commits"].get(sha)
        if commit is None or commit.get("active_review_id") != rid:
            raise StateError(f"review_id {rid} is not the active review for commit {sha}")

        commit["escalation_required"] = True
        commit["reopened_once"] = False
        commit["escalation_reason"] = cleaned_reason

        self._commit_and_save(state)
        return copy.deepcopy(commit)

    def resolve_escalation(self, commit_sha: str, decision: str, note: str) -> dict[str, Any]:
        sha = _require_non_empty_str(commit_sha, "commit_sha")
        cleaned_note = _require_non_empty_str(note, "note")
        if not isinstance(decision, str):
            raise StateError("decision must be a string")

        state = copy.deepcopy(self._state)
        commit = state["commits"].get(sha)
        if commit is None or not commit.get("escalation_required"):
            raise StateError(f"commit {sha} is not in EscalationRequired")

        if decision == "accept_current":
            active_rid = commit.get("active_review_id")
            if active_rid is None or active_rid not in state["reviews"]:
                raise StateError(f"commit {sha} has no active review")
            review = state["reviews"][active_rid]
            commit["escalation_required"] = False
            commit["reopened_once"] = False
            commit["escalation_note"] = cleaned_note
            review["human_override"] = True
            if len(review.get("required_unverified", [])) > 0:
                review["status"] = "PendingUnverified"
            else:
                review["status"] = "Approved"
                commit["revision_rounds"] = 0
        elif decision == "reopen_once":
            commit["escalation_required"] = False
            commit["reopened_once"] = True
            commit["escalation_note"] = cleaned_note
        else:
            raise StateError(f"invalid escalation decision: {decision!r}")

        self._commit_and_save(state)
        return copy.deepcopy(commit)

    def amend(
        self,
        old_commit_sha: str,
        new_commit_sha: str,
        reason: str,
        verified_cmd_ok: bool,
    ) -> dict[str, Any]:
        old_sha = _require_non_empty_str(old_commit_sha, "old_commit_sha")
        new_sha = _require_non_empty_str(new_commit_sha, "new_commit_sha")
        cleaned_reason = _require_non_empty_str(reason, "reason")

        if verified_cmd_ok is not True:
            raise StateError("verified_cmd_ok must be strictly True")
        if old_sha == new_sha:
            raise StateError("new_commit_sha must be distinct from old_commit_sha")

        state = copy.deepcopy(self._state)
        commits = state["commits"]
        reviews = state["reviews"]

        old_commit = commits.get(old_sha)
        if old_commit is None:
            raise StateError(f"unknown old_commit_sha: {old_sha}")
        if old_commit.get("escalation_required"):
            raise StateError(f"old_commit_sha {old_sha} is in EscalationRequired")

        old_rid = old_commit.get("active_review_id")
        if old_rid is None or old_rid not in reviews:
            raise StateError(f"old_commit_sha {old_sha} has no active review")
        old_review = reviews[old_rid]

        if old_review["status"] != "Approved" or len(old_review.get("required_unverified", [])) > 0:
            raise StateError(
                f"old_commit_sha {old_sha} must be Approved with zero unresolved required_unverified items"
            )
        if old_review.get("tier") == 0 or old_review.get("self_audit") is True:
            raise StateError("cannot amend a tier=0 / self_audit review")
        if old_review.get("human_override") is True:
            raise StateError("cannot amend a human_override review")

        old_depth = int(old_review.get("amend_depth", 0))
        if old_depth >= 1:
            raise StateError("cannot chain amends (amend_depth > 1)")

        existing_new = commits.get(new_sha)
        if existing_new is not None and existing_new.get("active_review_id") is not None:
            raise StateError(f"new_commit_sha {new_sha} already has an active review")

        base_rid = f"amend:{old_rid}:{new_sha}"
        new_rid = base_rid
        suffix = 1
        while new_rid in reviews:
            suffix += 1
            new_rid = f"{base_rid}:{suffix}"

        new_review = {
            "review_id": new_rid,
            "commit_sha": new_sha,
            "author_provider": old_review["author_provider"],
            "reviewer_provider": old_review["reviewer_provider"],
            "verdict": "Approved",
            "status": "Approved",
            "required_unverified": [],
            "resolved_unverified": {},
            "tier": old_review["tier"],
            "independent_session": old_review["independent_session"],
            "self_audit": False,
            "human_override": False,
            "amend_depth": old_depth + 1,
            "amended_from": old_sha,
            "amend_reason": cleaned_reason,
        }
        reviews[new_rid] = new_review
        commits[new_sha] = {
            "commit_sha": new_sha,
            "active_review_id": new_rid,
            "revision_rounds": 0,
            "escalation_required": False,
            "reopened_once": False,
            "escalation_reason": None,
            "escalation_note": None,
        }

        self._commit_and_save(state)
        return copy.deepcopy(new_review)

    def resolve_unverified(self, review_id: str, item_id: str, evidence: str) -> dict[str, Any]:
        rid = _require_non_empty_str(review_id, "review_id")
        item = _require_non_empty_str(item_id, "item_id")
        cleaned_evidence = _require_non_empty_str(evidence, "evidence")

        state = copy.deepcopy(self._state)
        review = state["reviews"].get(rid)
        if review is None:
            raise StateError(f"unknown review_id: {rid}")

        sha = review["commit_sha"]
        commit = state["commits"].get(sha)
        if commit is None or commit.get("active_review_id") != rid:
            raise StateError(f"review_id {rid} is not the active review for commit {sha}")
        if commit.get("escalation_required"):
            raise StateError(f"commit {sha} is in EscalationRequired")

        unresolved = review.get("required_unverified", [])
        if item not in unresolved:
            raise StateError(f"item_id {item!r} is not unresolved on review {rid}")

        unresolved.remove(item)
        review.setdefault("resolved_unverified", {})[item] = cleaned_evidence

        if len(unresolved) == 0 and review["status"] == "PendingUnverified":
            review["status"] = "Approved"
            commit["revision_rounds"] = 0
            commit["reopened_once"] = False

        self._commit_and_save(state)
        return copy.deepcopy(review)

    def _get_approved_active_review(self, commit_sha: str) -> dict[str, Any]:
        sha = _require_non_empty_str(commit_sha, "commit_sha")
        commit = self._state["commits"].get(sha)
        if commit is None:
            raise StateError(f"unknown commit_sha: {sha}")
        if commit.get("escalation_required"):
            raise StateError(f"commit {sha} is in EscalationRequired")
        active_rid = commit.get("active_review_id")
        if active_rid is None:
            raise StateError(f"commit {sha} has no active review")
        review = self._state["reviews"].get(active_rid)
        if review is None:
            raise StateError(f"active review {active_rid} not found")
        if review["status"] != "Approved":
            raise StateError(f"commit {sha} active review is not Approved (status={review['status']})")
        if len(review.get("required_unverified", [])) > 0:
            raise StateError(f"commit {sha} has unresolved required_unverified items")
        return review

    def check_merge(self, commit_sha: str) -> bool:
        self._get_approved_active_review(commit_sha)
        return True

    def check_push(self, commit_sha: str, allow_tier0: bool = False) -> bool:
        review = self._get_approved_active_review(commit_sha)
        if (review.get("tier") == 0 or review.get("self_audit") is True) and allow_tier0 is not True:
            raise StateError(f"commit {commit_sha} is a tier=0 self-audit approval; allow_tier0=True required")
        return True
