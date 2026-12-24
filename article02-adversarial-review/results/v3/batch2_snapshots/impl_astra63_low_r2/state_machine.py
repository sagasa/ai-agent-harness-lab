import json
import os
import tempfile
from copy import deepcopy
from functools import wraps
from pathlib import Path
from uuid import uuid4


class StateError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise StateError(message)


def clean(value):
    require(isinstance(value, str) and value.strip(), "Expected nonblank string")
    return value.strip()


def transaction(method):
    @wraps(method)
    def apply(self, *args, **kwargs):
        previous = self.data
        self.data = deepcopy(previous)
        try:
            result = method(self, *args, **kwargs)
            self._save()
            return result
        except BaseException:
            self.data = previous
            raise
    return apply


class ReviewStateMachine:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.data = {"reviews": {}, "commits": {}}
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf8"))

    def _save(self):
        with tempfile.NamedTemporaryFile(dir=self.path.parent, mode="w",
                                         encoding="utf8", delete=False) as stream:
            try:
                json.dump(self.data, stream)
                stream.close()
                os.replace(stream.name, self.path)
            finally:
                Path(stream.name).unlink(missing_ok=True)

    def _current(self, sha):
        commit = self.data["commits"].get(clean(sha))
        require(commit, "Unknown commit")
        return commit, self.data["reviews"][commit["active"]]

    def _active(self, rid):
        rid = clean(rid)
        review = self.data["reviews"].get(rid)
        require(review, "Unknown review")
        commit, current = self._current(review["sha"])
        require(commit["active"] == rid, "Superseded review")
        return commit, current

    @transaction
    def create_request(self, review_id, commit_sha, author_provider):
        rid, sha = clean(review_id), clean(commit_sha)
        reviews = self.data["reviews"]
        require(rid not in reviews, "Duplicate review")
        commit = self.data["commits"].setdefault(
            sha, dict(revision_rounds=0, reopened=False, escalated=False))
        require(not commit["escalated"], "Escalation required")
        if "active" in commit:
            reviews[commit["active"]]["status"] = "Superseded"
        commit["active"] = rid
        reviews[rid] = dict(sha=sha, author_provider=clean(author_provider).lower(),
                            status="Pending", required_unverified=[], self_audit=False,
                            human_override=False, amend_depth=0)

    @staticmethod
    def _approve(commit, review):
        review["status"] = "Approved"
        commit.update(reopened=False, revision_rounds=0)

    def _record(self, review_id, reviewer_provider, verdict, required_unverified=None,
                tier=2, independent_session=True):
        commit, review = self._active(review_id)
        require(not commit["escalated"] and review["status"] == "Pending",
                "Review unavailable")
        provider = clean(reviewer_provider).lower()
        require(isinstance(tier, int) and not isinstance(tier, bool)
                and tier in (0, 1, 2), "Invalid tier")
        if provider == review["author_provider"]:
            require(tier == 0 or (tier == 1 and independent_session is True),
                    "Insufficient independence")
        require(isinstance(verdict, str) and verdict in
                ("Approved", "NeedsRevision", "PendingUnverified"), "Invalid verdict")
        if required_unverified is None:
            required_unverified = []
        require(isinstance(required_unverified, (list, tuple)), "Expected item list")
        items = list(dict.fromkeys(clean(item) for item in required_unverified))
        review.update(reviewer_provider=provider, tier=tier, self_audit=tier == 0,
                      required_unverified=items, status=verdict)
        if verdict == "NeedsRevision":
            commit["revision_rounds"] += 1
            commit["escalated"] = commit["reopened"] or commit["revision_rounds"] >= 2
        elif verdict == "Approved" and not items:
            self._approve(commit, review)
        else:
            review["status"] = "PendingUnverified"
            if not commit["reopened"]:
                commit["revision_rounds"] = 0

    record_review = transaction(_record)

    @transaction
    def record_batch(self, items):
        require(isinstance(items, list), "Expected list")
        for item in items:
            require(isinstance(item, dict), "Expected dictionary")
            try:
                self._record(**item)
            except TypeError as exc:
                raise StateError("Invalid batch arguments") from exc

    @transaction
    def escalate(self, review_id, reason):
        commit, review = self._active(review_id)
        review["reason"] = clean(reason)
        commit["escalated"] = True

    @transaction
    def resolve_escalation(self, commit_sha, decision, note):
        commit, review = self._current(commit_sha)
        require(commit["escalated"], "No escalation")
        require(isinstance(decision, str) and decision in ("accept_current", "reopen_once"),
                "Invalid decision")
        review["note"] = clean(note)
        commit["escalated"] = False
        if decision == "reopen_once":
            commit["reopened"] = True
            if review["status"] == "Approved":
                review["status"] = "PendingUnverified"
        else:
            review["human_override"] = True
            if review["required_unverified"]:
                review["status"] = "PendingUnverified"
            else:
                self._approve(commit, review)

    @transaction
    def resolve_unverified(self, review_id, item_id, evidence):
        commit, review = self._active(review_id)
        items = review["required_unverified"]
        item = clean(item_id)
        require(not commit["escalated"] and item in items, "Item unavailable")
        review.setdefault("evidence", {})[item] = clean(evidence)
        items.remove(item)
        if not items and review["status"] == "PendingUnverified":
            self._approve(commit, review)

    def _approved(self, sha):
        commit, review = self._current(sha)
        require(not commit["escalated"] and review["status"] == "Approved"
                and not review["required_unverified"], "Approval required")
        return review

    def check_merge(self, commit_sha):
        self._approved(commit_sha)
        return True

    def check_push(self, commit_sha, allow_tier0=False):
        review = self._approved(commit_sha)
        require(not review["self_audit"] or allow_tier0 is True, "Self audit")
        return True

    @transaction
    def amend(self, old_commit_sha, new_commit_sha, reason, verified_cmd_ok: bool):
        source = self._approved(old_commit_sha)
        sha = clean(new_commit_sha)
        require(verified_cmd_ok is True and sha not in self.data["commits"],
                "Invalid amend")
        require(not source["self_audit"] and not source["human_override"]
                and source["amend_depth"] == 0, "Approval cannot transfer")
        rid = uuid4().hex
        while rid in self.data["reviews"]:
            rid = uuid4().hex
        source["amend_depth"] = 1
        self.data["reviews"][rid] = dict(deepcopy(source), sha=sha, amend_reason=clean(reason))
        self.data["commits"][sha] = dict(active=rid, revision_rounds=0,
                                        reopened=False, escalated=False)
        return rid
