import json
import os
from copy import deepcopy
from pathlib import Path
from tempfile import NamedTemporaryFile


class StateError(ValueError):
    pass


def require(condition):
    if not condition:
        raise StateError("Invalid review argument or transition")


def clean(value):
    require(isinstance(value, str) and value.strip())
    return value.strip()


def approve(commit, review):
    review["status"] = "Approved"
    commit.update(rounds=0, reopened=False)


class ReviewStateMachine:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.data = (json.loads(self.path.read_text(encoding="utf8"))
                     if self.path.exists() else {"commits": {}, "reviews": {}})

    def _save(self, data):
        with NamedTemporaryFile(dir=self.path.parent, mode="w", encoding="utf8",
                                delete=False) as temp:
            try:
                json.dump(data, temp)
                temp.close()
                os.replace(temp.name, self.path)
            finally:
                Path(temp.name).unlink(missing_ok=True)
        self.data = data

    @staticmethod
    def _current(data, sha):
        commit = data["commits"].get(clean(sha))
        require(commit is not None)
        return commit, data["reviews"][commit["active"]]

    @classmethod
    def _active(cls, data, review_id):
        key = "request:" + clean(review_id)
        review = data["reviews"].get(key)
        require(review is not None)
        commit, current = cls._current(data, review["sha"])
        require(commit["active"] == key and not commit["escalated"])
        return commit, current

    def create_request(self, review_id, commit_sha, author_provider):
        key, sha = "request:" + clean(review_id), clean(commit_sha)
        author = clean(author_provider).lower()
        data = deepcopy(self.data)
        reviews = data["reviews"]
        require(key not in reviews)
        commit = data["commits"].setdefault(
            sha, dict(rounds=0, reopened=False, escalated=False))
        require(not commit["escalated"])
        if "active" in commit:
            reviews[commit["active"]]["status"] = "Superseded"
        reviews[key] = dict(sha=sha, author=author, status="Pending", items=[],
                            self_audit=False, human_override=False, amend_depth=0)
        commit["active"] = key
        self._save(data)

    def record_review(self, review_id, reviewer_provider, verdict,
                      required_unverified=None, tier=2, independent_session=True):
        self.record_batch([dict(review_id=review_id, reviewer_provider=reviewer_provider,
                                verdict=verdict, required_unverified=required_unverified,
                                tier=tier, independent_session=independent_session)])

    def record_batch(self, items):
        require(isinstance(items, list))
        data = deepcopy(self.data)
        required = {"review_id", "reviewer_provider", "verdict"}
        allowed = required | {"tier", "required_unverified", "independent_session"}
        for item in items:
            require(isinstance(item, dict) and required <= item.keys() <= allowed)
            self._record(data, **item)
        self._save(data)

    def _record(self, data, review_id, reviewer_provider, verdict,
                required_unverified=None, tier=2, independent_session=True):
        commit, review = self._active(data, review_id)
        require(review["status"] == "Pending")
        reviewer = clean(reviewer_provider).lower()
        require(isinstance(verdict, str) and verdict in
                ("Approved", "NeedsRevision", "PendingUnverified"))
        require(isinstance(tier, int) and not isinstance(tier, bool)
                and tier in (0, 1, 2))
        if tier == 1:
            require(isinstance(independent_session, bool))
        if reviewer == review["author"]:
            require(tier == 0 or (tier == 1 and independent_session is True))
        items = [] if required_unverified is None else required_unverified
        require(isinstance(items, (list, tuple)))
        unresolved = list(dict.fromkeys(clean(item) for item in items))
        if verdict == "Approved" and unresolved:
            verdict = "PendingUnverified"
        review.update(status=verdict, reviewer=reviewer, items=unresolved,
                      tier=tier, self_audit=tier == 0)
        if verdict == "Approved":
            approve(commit, review)
        elif verdict == "NeedsRevision":
            commit["rounds"] += 1
            commit["escalated"] = commit["reopened"] or commit["rounds"] >= 2
        elif not commit["reopened"]:
            commit["rounds"] = 0

    def escalate(self, review_id, reason):
        data = deepcopy(self.data)
        commit, review = self._active(data, review_id)
        review["reason"] = clean(reason)
        commit["escalated"] = True
        self._save(data)

    def resolve_escalation(self, commit_sha, decision, note):
        data = deepcopy(self.data)
        commit, review = self._current(data, commit_sha)
        require(commit["escalated"] and isinstance(decision, str)
                and decision in ("accept_current", "reopen_once"))
        review["note"] = clean(note)
        commit["escalated"] = False
        if decision == "reopen_once":
            commit["reopened"] = True
            if review["status"] == "Approved":
                review["status"] = "NeedsRevision"
        else:
            review["human_override"] = True
            if review["items"]:
                review["status"] = "PendingUnverified"
            else:
                approve(commit, review)
        self._save(data)

    def resolve_unverified(self, review_id, item_id, evidence):
        data = deepcopy(self.data)
        commit, review = self._active(data, review_id)
        item = clean(item_id)
        require(item in review["items"])
        review.setdefault("evidence", {})[item] = clean(evidence)
        review["items"].remove(item)
        if not review["items"] and review["status"] == "PendingUnverified":
            approve(commit, review)
        self._save(data)

    def _approved(self, sha):
        commit, review = self._current(self.data, sha)
        require(not commit["escalated"] and review["status"] == "Approved"
                and not review["items"])
        return review

    def check_merge(self, commit_sha):
        self._approved(commit_sha)
        return True

    def check_push(self, commit_sha, allow_tier0=False):
        require(not self._approved(commit_sha)["self_audit"] or allow_tier0 is True)
        return True

    def amend(self, old_commit_sha, new_commit_sha, reason, verified_cmd_ok):
        source = self._approved(old_commit_sha)
        sha = clean(new_commit_sha)
        require(verified_cmd_ok is True and sha not in self.data["commits"])
        require(not source["self_audit"] and not source["human_override"]
                and source["amend_depth"] == 0)
        data = deepcopy(self.data)
        commit, review = self._current(data, old_commit_sha)
        review["amend_depth"] = 1
        key = "amend:" + commit["active"]
        data["reviews"][key] = dict(review, sha=sha, amend_reason=clean(reason))
        data["commits"][sha] = dict(commit, active=key)
        self._save(data)
