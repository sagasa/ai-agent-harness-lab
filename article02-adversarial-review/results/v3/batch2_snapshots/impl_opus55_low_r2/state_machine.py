"""Review state machine with atomic JSON persistence (stdlib only)."""
import copy
import json
import os
import tempfile
from pathlib import Path

VERDICTS = ("Approved", "NeedsRevision", "PendingUnverified")
ACTIVE_STATUSES = ("Pending", "Approved", "NeedsRevision", "PendingUnverified")


class StateError(ValueError):
    pass


def _nonempty_str(value, name):
    if not isinstance(value, str) or not value.strip():
        raise StateError(f"{name} must be a non-empty string")
    return value.strip()


def _provider(value, name):
    if not isinstance(value, str) or not value.strip():
        raise StateError(f"{name} must be a non-empty string")
    return value.strip().lower()


def _strict_bool(value, name):
    if not isinstance(value, bool):
        raise StateError(f"{name} must be a bool")
    return value


class ReviewStateMachine:
    def __init__(self, path):
        self.path = Path(path)
        self.state = {"reviews": {}, "commits": {}}
        if self.path.exists():
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or not isinstance(data.get("reviews"), dict) \
                    or not isinstance(data.get("commits"), dict):
                raise StateError("corrupt state file")
            self.state = data

    # ---------- persistence ----------
    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".sm-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.state, f, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _transaction(self, fn):
        snapshot = copy.deepcopy(self.state)
        try:
            result = fn()
            self._save()
        except BaseException:
            self.state = snapshot
            raise
        return result

    # ---------- helpers ----------
    @property
    def _reviews(self):
        return self.state["reviews"]

    @property
    def _commits(self):
        return self.state["commits"]

    def _active_review(self, review_id):
        if not isinstance(review_id, str) or review_id.strip() not in self._reviews:
            raise StateError("unknown review_id")
        rev = self._reviews[review_id.strip()]
        commit = self._commits[rev["commit_sha"]]
        if commit["active"] != rev["review_id"]:
            raise StateError("review is not the commit's active review")
        return rev, commit

    def get_review(self, review_id):
        return copy.deepcopy(self._reviews[review_id])

    def get_commit(self, commit_sha):
        return copy.deepcopy(self._commits[commit_sha])

    def status(self, commit_sha):
        c = self._commits.get(commit_sha)
        if c is None:
            return None
        if c["escalated"]:
            return "EscalationRequired"
        if c["active"] is None:
            return None
        return self._reviews[c["active"]]["status"]

    @staticmethod
    def _validate_tier(tier):
        if not isinstance(tier, int) or isinstance(tier, bool) or tier not in (0, 1, 2):
            raise StateError("tier must be int in {0,1,2}")

    @staticmethod
    def _validate_unverified(items):
        if items is None:
            return []
        if not isinstance(items, (list, tuple)):
            raise StateError("required_unverified must be None, list or tuple")
        out = []
        for it in items:
            if not isinstance(it, str) or not it.strip():
                raise StateError("required_unverified items must be non-empty strings")
            out.append(it.strip())
        return out

    def _mark_approved(self, rev, commit):
        rev["status"] = "Approved"
        commit["revision_rounds"] = 0
        commit["reopened"] = False

    # ---------- API ----------
    def create_request(self, review_id, commit_sha, author_provider):
        rid = _nonempty_str(review_id, "review_id")
        sha = _nonempty_str(commit_sha, "commit_sha")
        author = _provider(author_provider, "author_provider")

        def op():
            if rid in self._reviews:
                raise StateError("duplicate review_id")
            commit = self._commits.setdefault(
                sha, {"active": None, "escalated": False, "revision_rounds": 0, "reopened": False})
            if commit["escalated"]:
                raise StateError("commit is in EscalationRequired")
            prev = commit["active"]
            if prev is not None and self._reviews[prev]["status"] in ACTIVE_STATUSES:
                self._reviews[prev]["status"] = "Superseded"
            self._reviews[rid] = {
                "review_id": rid, "commit_sha": sha, "author_provider": author,
                "reviewer_provider": None, "status": "Pending", "tier": None,
                "self_audit": False, "human_override": False,
                "required_unverified": [], "recorded": False, "amend_depth": 0,
            }
            commit["active"] = rid

        self._transaction(op)

    def _record(self, review_id, reviewer_provider, verdict, required_unverified=None,
                tier=2, independent_session=True):
        reviewer = _provider(reviewer_provider, "reviewer_provider")
        if not isinstance(verdict, str) or verdict not in VERDICTS:
            raise StateError("invalid verdict")
        items = self._validate_unverified(required_unverified)
        self._validate_tier(tier)
        rev, commit = self._active_review(review_id)
        if rev["recorded"]:
            raise StateError("review already recorded")
        if commit["escalated"]:
            raise StateError("commit is in EscalationRequired")
        same = rev["author_provider"] == reviewer
        self_audit = False
        if tier == 2:
            if same:
                raise StateError("tier 2 requires distinct providers")
        elif tier == 1:
            if same and independent_session is not True:
                raise StateError("tier 1 same-provider requires independent_session=True")
            if not isinstance(independent_session, bool):
                raise StateError("independent_session must be bool")
        else:
            self_audit = True
        rev.update(reviewer_provider=reviewer, tier=tier, self_audit=self_audit,
                   required_unverified=items, recorded=True)
        if verdict == "NeedsRevision":
            rev["status"] = "NeedsRevision"
            commit["revision_rounds"] += 1
            if commit["reopened"] or commit["revision_rounds"] >= 2:
                commit["escalated"] = True
        elif verdict == "Approved" and not items:
            self._mark_approved(rev, commit)
        else:
            rev["status"] = "PendingUnverified"

    def record_review(self, review_id, reviewer_provider, verdict, required_unverified=None,
                      tier=2, independent_session=True):
        self._transaction(lambda: self._record(review_id, reviewer_provider, verdict,
                                               required_unverified, tier, independent_session))

    def record_batch(self, items):
        if not isinstance(items, list):
            raise StateError("items must be a list")
        allowed = {"review_id", "reviewer_provider", "verdict",
                   "required_unverified", "tier", "independent_session"}

        def op():
            for item in items:
                if not isinstance(item, dict):
                    raise StateError("batch item must be a dict")
                for k in ("review_id", "reviewer_provider", "verdict"):
                    if k not in item:
                        raise StateError(f"missing key {k}")
                if set(item) - allowed:
                    raise StateError("unknown batch keys")
                self._record(item["review_id"], item["reviewer_provider"], item["verdict"],
                             item.get("required_unverified"), item.get("tier", 2),
                             item.get("independent_session", True))

        self._transaction(op)

    def escalate(self, review_id, reason):
        _nonempty_str(reason, "reason")

        def op():
            rev, commit = self._active_review(review_id)
            if commit["escalated"]:
                raise StateError("already escalated")
            commit["escalated"] = True

        self._transaction(op)

    def resolve_escalation(self, commit_sha, decision, note):
        sha = _nonempty_str(commit_sha, "commit_sha")
        _nonempty_str(note, "note")
        if decision not in ("accept_current", "reopen_once"):
            raise StateError("invalid decision")

        def op():
            commit = self._commits.get(sha)
            if commit is None or not commit["escalated"]:
                raise StateError("commit is not in EscalationRequired")
            commit["escalated"] = False
            if decision == "accept_current":
                rev = self._reviews[commit["active"]]
                rev["human_override"] = True
                if rev["required_unverified"]:
                    rev["status"] = "PendingUnverified"
                else:
                    self._mark_approved(rev, commit)
            else:
                commit["reopened"] = True

        self._transaction(op)

    def resolve_unverified(self, review_id, item_id, evidence):
        def op():
            rev, commit = self._active_review(review_id)
            if commit["escalated"]:
                raise StateError("commit is in EscalationRequired")
            if not isinstance(item_id, str) or item_id.strip() not in rev["required_unverified"]:
                raise StateError("item_id not unresolved")
            _nonempty_str(evidence, "evidence")
            rev["required_unverified"].remove(item_id.strip())
            if not rev["required_unverified"] and rev["status"] == "PendingUnverified":
                self._mark_approved(rev, commit)

        self._transaction(op)

    def amend(self, old_commit_sha, new_commit_sha, reason, verified_cmd_ok):
        old = _nonempty_str(old_commit_sha, "old_commit_sha")
        new = _nonempty_str(new_commit_sha, "new_commit_sha")
        _nonempty_str(reason, "reason")
        if verified_cmd_ok is not True:
            raise StateError("verified_cmd_ok must be exactly True")
        if old == new:
            raise StateError("new_commit_sha must differ")

        def op():
            oc = self._commits.get(old)
            if oc is None or oc["escalated"] or oc["active"] is None:
                raise StateError("old commit not approved")
            src = self._reviews[oc["active"]]
            if src["status"] != "Approved" or src["required_unverified"]:
                raise StateError("old commit not approved")
            if src["self_audit"] or src["tier"] == 0 or src["human_override"]:
                raise StateError("source review not eligible for amend")
            if src["amend_depth"] >= 1:
                raise StateError("amend chaining not allowed")
            nc = self._commits.get(new)
            if nc is not None and (nc["active"] is not None or nc["escalated"]):
                raise StateError("new commit already has an active review")
            new_id = f"{src['review_id']}::amend::{new}"
            if new_id in self._reviews:
                raise StateError("amend review id collision")
            rev = copy.deepcopy(src)
            rev.update(review_id=new_id, commit_sha=new, amend_depth=src["amend_depth"] + 1,
                       amended_from=src["review_id"], amend_reason=reason.strip())
            self._reviews[new_id] = rev
            self._commits[new] = {"active": new_id, "escalated": False,
                                  "revision_rounds": 0, "reopened": False}

        self._transaction(op)

    def _check(self, commit_sha):
        if not isinstance(commit_sha, str) or commit_sha.strip() not in self._commits:
            raise StateError("unknown commit")
        commit = self._commits[commit_sha.strip()]
        if commit["escalated"]:
            raise StateError("EscalationRequired")
        if commit["active"] is None:
            raise StateError("no active review")
        rev = self._reviews[commit["active"]]
        if rev["status"] != "Approved":
            raise StateError(f"status is {rev['status']}")
        if rev["required_unverified"]:
            raise StateError("unresolved required_unverified")
        return rev

    def check_merge(self, commit_sha):
        self._check(commit_sha)
        return True

    def check_push(self, commit_sha, allow_tier0=False):
        rev = self._check(commit_sha)
        if (rev["self_audit"] or rev["tier"] == 0) and allow_tier0 is not True:
            raise StateError("tier 0 approval cannot be pushed")
        return True
