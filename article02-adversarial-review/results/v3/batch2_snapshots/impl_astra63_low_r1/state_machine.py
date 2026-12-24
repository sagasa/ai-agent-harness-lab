import json
import os
import tempfile
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path


class StateError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise StateError(message)


def clean(value):
    require(isinstance(value, str) and value.strip(), "Expected nonblank string")
    return value.strip()


def finish(commit, review, status):
    review["status"] = status
    if status == "Approved":
        commit.update(rounds=0, reopened=False)


def active(state, review_id):
    key = clean(review_id)
    review = state["reviews"].get(key)
    require(review, "Unknown review")
    commit = state["commits"][review["sha"]]
    require(commit["active"] == key, "Inactive review")
    return commit, review


def current(state, sha):
    commit = state["commits"].get(clean(sha))
    require(commit and commit["active"] is not None, "No active review")
    return commit, state["reviews"][commit["active"]]


class ReviewStateMachine:
    def __init__(self, path: Path | str):
        require(isinstance(path, (Path, str)), "Invalid path")
        self.path = Path(path)
        self.state = {"reviews": {}, "commits": {}}
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding="utf8"))

    @contextmanager
    def _transaction(self):
        state = deepcopy(self.state)
        yield state
        with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent,
                                         delete=False, encoding="utf8") as stream:
            try:
                json.dump(state, stream)
                stream.close()
                os.replace(stream.name, self.path)
            finally:
                Path(stream.name).unlink(missing_ok=True)
        self.state = state

    def create_request(self, review_id, commit_sha, author_provider):
        key, sha = clean(review_id), clean(commit_sha)
        author = clean(author_provider).lower()
        with self._transaction() as state:
            reviews = state["reviews"]
            require(key not in reviews, "Duplicate review")
            commit = state["commits"].setdefault(
                sha, dict(active=None, rounds=0, reopened=False, escalated=False))
            require(not commit["escalated"], "Escalated")
            if commit["active"] is not None:
                reviews[commit["active"]]["status"] = "Superseded"
            commit["active"] = key
            reviews[key] = dict(sha=sha, author=author, status="Pending",
                                unresolved=[], self_audit=False, human_override=False,
                                amend_depth=0)

    def record_review(self, review_id, reviewer_provider, verdict,
                      required_unverified=None, tier=2, independent_session=True):
        self.record_batch([dict(review_id=review_id, reviewer_provider=reviewer_provider,
                                verdict=verdict, required_unverified=required_unverified,
                                tier=tier, independent_session=independent_session)])

    def record_batch(self, items):
        require(isinstance(items, list), "Expected list")
        required = {"review_id", "reviewer_provider", "verdict"}
        allowed = required | {"required_unverified", "tier", "independent_session"}
        with self._transaction() as state:
            for item in items:
                require(isinstance(item, dict) and required <= item.keys() <= allowed,
                        "Invalid batch fields")
                self._record(state, **item)

    @staticmethod
    def _record(state, review_id, reviewer_provider, verdict,
                required_unverified=None, tier=2, independent_session=True):
        commit, review = active(state, review_id)
        require(not commit["escalated"] and review["status"] == "Pending",
                "Review unavailable")
        provider = clean(reviewer_provider).lower()
        require(isinstance(tier, int) and not isinstance(tier, bool)
                and tier in (0, 1, 2), "Invalid tier")
        if tier == 1:
            require(isinstance(independent_session, bool), "Expected boolean")
        if provider == review["author"]:
            require(tier == 0 or (tier == 1 and independent_session is True),
                    "Insufficient independence")
        require(isinstance(verdict, str) and verdict in
                ("Approved", "NeedsRevision", "PendingUnverified"), "Invalid verdict")
        require(required_unverified is None or isinstance(required_unverified, (list, tuple)),
                "Invalid items")
        items = list(dict.fromkeys(clean(x) for x in required_unverified or ()))
        review.update(reviewer=provider, tier=tier, self_audit=tier == 0, unresolved=items)
        if verdict == "Approved" and items:
            verdict = "PendingUnverified"
        if verdict == "NeedsRevision":
            commit["rounds"] += 1
            commit["escalated"] = commit["reopened"] or commit["rounds"] >= 2
        elif not commit["reopened"]:
            commit["rounds"] = 0
        finish(commit, review, verdict)

    def escalate(self, review_id, reason):
        with self._transaction() as state:
            commit, _ = active(state, review_id)
            commit.update(escalated=True, reason=clean(reason))

    def resolve_escalation(self, commit_sha, decision, note):
        with self._transaction() as state:
            commit, review = current(state, commit_sha)
            require(commit["escalated"], "No escalation")
            commit.update(escalated=False, note=clean(note))
            require(isinstance(decision, str), "Invalid decision")
            if decision == "accept_current":
                review["human_override"] = True
                finish(commit, review, "PendingUnverified" if review["unresolved"]
                       else "Approved")
            elif decision == "reopen_once":
                review["status"] = "Superseded"
                commit.update(active=None, reopened=True)
            else:
                raise StateError("Invalid decision")

    def resolve_unverified(self, review_id, item_id, evidence):
        with self._transaction() as state:
            commit, review = active(state, review_id)
            key = clean(item_id)
            require(not commit["escalated"] and key in review["unresolved"],
                    "Cannot resolve item")
            review.setdefault("evidence", {})[key] = clean(evidence)
            review["unresolved"].remove(key)
            if not review["unresolved"] and review["status"] == "PendingUnverified":
                finish(commit, review, "Approved")

    def _approved(self, commit_sha):
        commit, review = current(self.state, commit_sha)
        require(not commit["escalated"] and review["status"] == "Approved"
                and not review["unresolved"], "Approval required")
        return review

    def check_merge(self, commit_sha):
        self._approved(commit_sha)
        return True

    def check_push(self, commit_sha, allow_tier0=False):
        review = self._approved(commit_sha)
        require(not review["self_audit"] or allow_tier0 is True, "Self audit")
        return True

    def amend(self, old_commit_sha, new_commit_sha, reason, verified_cmd_ok):
        source = self._approved(old_commit_sha)
        sha = clean(new_commit_sha)
        require(verified_cmd_ok is True and not source["self_audit"]
                and not source["human_override"] and not source["amend_depth"],
                "Cannot amend")
        with self._transaction() as state:
            target = state["commits"].get(sha)
            require(not target or target["active"] is None, "Target occupied")
            # Leading space is reserved for internal IDs, outside public ID space.
            key = " " + sha
            source_copy = deepcopy(source)
            source_copy.update(sha=sha, amend_depth=1, reason=clean(reason))
            state["reviews"][key] = source_copy
            state["commits"][sha] = dict(active=key, rounds=0, reopened=False,
                                          escalated=False)
            current(state, old_commit_sha)[1]["amend_depth"] = 1
