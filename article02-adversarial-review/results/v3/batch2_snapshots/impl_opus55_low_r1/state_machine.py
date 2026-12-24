"""Review state machine with atomic JSON persistence (EXP3_SPEC v2)."""
import copy
import json
import os
import tempfile
from pathlib import Path

PENDING = "Pending"
APPROVED = "Approved"
NEEDS_REVISION = "NeedsRevision"
PENDING_UNVERIFIED = "PendingUnverified"
SUPERSEDED = "Superseded"
VERDICTS = (APPROVED, NEEDS_REVISION, PENDING_UNVERIFIED)
ACTIVE_STATUSES = (PENDING, APPROVED, NEEDS_REVISION, PENDING_UNVERIFIED)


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


def _tier(value):
    if not isinstance(value, int) or isinstance(value, bool) or value not in (0, 1, 2):
        raise StateError("tier must be int in {0,1,2}")
    return value


def _strict_bool(value, name):
    if not isinstance(value, bool):
        raise StateError(f"{name} must be a bool")
    return value


def _unverified(value):
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise StateError("required_unverified must be None or list/tuple")
    out = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise StateError("required_unverified items must be non-empty strings")
        out.append(item.strip())
    return out


class ReviewStateMachine:
    def __init__(self, path):
        self.path = Path(path)
        self._state = {"reviews": {}, "commits": {}}
        if self.path.exists():
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if (not isinstance(data, dict) or not isinstance(data.get("reviews"), dict)
                    or not isinstance(data.get("commits"), dict)):
                raise StateError("corrupt state file")
            self._state = data

    # ---------- persistence ----------
    def _save(self, state):
        directory = self.path.parent if str(self.path.parent) else Path(".")
        fd, tmp = tempfile.mkstemp(dir=str(directory), prefix=".sm-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(state, fh, indent=2, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _mutate(self, fn):
        """Apply fn to a deep copy; persist then swap in. All-or-nothing."""
        draft = copy.deepcopy(self._state)
        result = fn(draft)
        self._save(draft)
        self._state = draft
        return result

    # ---------- read helpers ----------
    def get_review(self, review_id):
        r = self._state["reviews"].get(review_id)
        return copy.deepcopy(r) if r else None

    def get_commit(self, commit_sha):
        c = self._state["commits"].get(commit_sha)
        return copy.deepcopy(c) if c else None

    @staticmethod
    def _commit(state, sha):
        return state["commits"].setdefault(sha, {
            "active": None, "escalated": False, "revision_rounds": 0, "reopened": False,
        })

    @staticmethod
    def _active_review(state, review_id):
        if not isinstance(review_id, str):
            raise StateError("review_id must be a string")
        review = state["reviews"].get(review_id)
        if review is None:
            raise StateError(f"unknown review_id {review_id!r}")
        commit = state["commits"].get(review["commit_sha"])
        if commit is None or commit["active"] != review_id:
            raise StateError(f"review_id {review_id!r} is not active")
        return review, commit

    # ---------- operations ----------
    def create_request(self, review_id, commit_sha, author_provider):
        rid = _nonempty_str(review_id, "review_id")
        sha = _nonempty_str(commit_sha, "commit_sha")
        author = _provider(author_provider, "author_provider")

        def fn(state):
            if rid in state["reviews"]:
                raise StateError(f"duplicate review_id {rid!r}")
            commit = self._commit(state, sha)
            if commit["escalated"]:
                raise StateError("commit is in EscalationRequired")
            prev = commit["active"]
            if prev is not None:
                prev_r = state["reviews"][prev]
                if prev_r["status"] in ACTIVE_STATUSES:
                    prev_r["status"] = SUPERSEDED
            state["reviews"][rid] = {
                "review_id": rid, "commit_sha": sha, "author_provider": author,
                "reviewer_provider": None, "status": PENDING, "tier": None,
                "self_audit": False, "human_override": False,
                "required_unverified": [], "recorded": False, "amend_depth": 0,
            }
            commit["active"] = rid
        self._mutate(fn)

    def _apply_review(self, state, review_id, reviewer_provider, verdict,
                      required_unverified, tier, independent_session):
        reviewer = _provider(reviewer_provider, "reviewer_provider")
        if not isinstance(verdict, str) or verdict not in VERDICTS:
            raise StateError(f"invalid verdict {verdict!r}")
        items = _unverified(required_unverified)
        tier = _tier(tier)
        independent_session = _strict_bool(independent_session, "independent_session")
        review, commit = self._active_review(state, review_id)
        if review["recorded"]:
            raise StateError("review already recorded")
        if commit["escalated"]:
            raise StateError("commit is in EscalationRequired")
        same = review["author_provider"] == reviewer
        if tier == 2 and same:
            raise StateError("tier 2 requires distinct providers")
        if tier == 1 and same and independent_session is not True:
            raise StateError("tier 1 same-provider requires independent_session=True")
        status = verdict
        if verdict == APPROVED and items:
            status = PENDING_UNVERIFIED
        review.update({
            "reviewer_provider": reviewer, "status": status, "tier": tier,
            "self_audit": tier == 0 and same, "required_unverified": items,
            "recorded": True,
        })
        if tier == 0:
            review["self_audit"] = True
        if status == NEEDS_REVISION:
            commit["revision_rounds"] += 1
            if commit["reopened"] or commit["revision_rounds"] >= 2:
                commit["escalated"] = True
        elif status == APPROVED:
            commit["revision_rounds"] = 0
            commit["reopened"] = False

    def record_review(self, review_id, reviewer_provider, verdict,
                      required_unverified=None, tier=2, independent_session=True):
        self._mutate(lambda s: self._apply_review(
            s, review_id, reviewer_provider, verdict, required_unverified,
            tier, independent_session))

    def record_batch(self, items):
        if not isinstance(items, list):
            raise StateError("items must be a list")
        required = ("review_id", "reviewer_provider", "verdict")
        allowed = set(required) | {"required_unverified", "tier", "independent_session"}

        def fn(state):
            for item in items:
                if not isinstance(item, dict):
                    raise StateError("batch item must be a dict")
                missing = [k for k in required if k not in item]
                if missing:
                    raise StateError(f"batch item missing keys {missing}")
                extra = set(item) - allowed
                if extra:
                    raise StateError(f"batch item has unknown keys {sorted(extra)}")
                self._apply_review(
                    state, item["review_id"], item["reviewer_provider"], item["verdict"],
                    item.get("required_unverified"), item.get("tier", 2),
                    item.get("independent_session", True))
        self._mutate(fn)

    def escalate(self, review_id, reason):
        _nonempty_str(reason, "reason")

        def fn(state):
            _, commit = self._active_review(state, review_id)
            commit["escalated"] = True
        self._mutate(fn)

    def resolve_escalation(self, commit_sha, decision, note):
        sha = _nonempty_str(commit_sha, "commit_sha")
        _nonempty_str(note, "note")
        if decision not in ("accept_current", "reopen_once"):
            raise StateError(f"invalid decision {decision!r}")

        def fn(state):
            commit = state["commits"].get(sha)
            if commit is None or not commit["escalated"]:
                raise StateError("commit is not in EscalationRequired")
            commit["escalated"] = False
            if decision == "accept_current":
                review = state["reviews"][commit["active"]]
                review["human_override"] = True
                review["recorded"] = True
                review["status"] = (PENDING_UNVERIFIED if review["required_unverified"]
                                    else APPROVED)
                commit["reopened"] = False
                commit["revision_rounds"] = 0
            else:
                commit["reopened"] = True
        self._mutate(fn)

    def resolve_unverified(self, review_id, item_id, evidence):
        _nonempty_str(evidence, "evidence")

        def fn(state):
            review, commit = self._active_review(state, review_id)
            if commit["escalated"]:
                raise StateError("commit is in EscalationRequired")
            if not isinstance(item_id, str) or item_id not in review["required_unverified"]:
                raise StateError(f"item {item_id!r} is not unresolved")
            review["required_unverified"].remove(item_id)
            if not review["required_unverified"] and review["status"] == PENDING_UNVERIFIED:
                review["status"] = APPROVED
                commit["reopened"] = False
                commit["revision_rounds"] = 0
        self._mutate(fn)

    def amend(self, old_commit_sha, new_commit_sha, reason, verified_cmd_ok):
        old = _nonempty_str(old_commit_sha, "old_commit_sha")
        new = _nonempty_str(new_commit_sha, "new_commit_sha")
        _nonempty_str(reason, "reason")
        if verified_cmd_ok is not True:
            raise StateError("verified_cmd_ok must be exactly True")
        if old == new:
            raise StateError("new_commit_sha must differ from old_commit_sha")

        def fn(state):
            src_commit = state["commits"].get(old)
            if src_commit is None or src_commit["active"] is None:
                raise StateError("old commit has no active review")
            if src_commit["escalated"]:
                raise StateError("old commit is in EscalationRequired")
            src = state["reviews"][src_commit["active"]]
            if src["status"] != APPROVED or src["required_unverified"]:
                raise StateError("old commit is not cleanly Approved")
            if src["self_audit"] or src["tier"] == 0 or src["human_override"]:
                raise StateError("tier-0 / human-override approvals cannot be amended")
            if src["amend_depth"] >= 1:
                raise StateError("amend chaining is not allowed")
            dst_commit = state["commits"].get(new)
            if dst_commit is not None and (dst_commit["active"] is not None
                                           or dst_commit["escalated"]):
                raise StateError("new commit already has an active review")
            new_id = f"{src['review_id']}@amend:{new}"
            if new_id in state["reviews"]:
                raise StateError("amended review id collision")
            carried = copy.deepcopy(src)
            carried.update({"review_id": new_id, "commit_sha": new,
                            "amend_depth": src["amend_depth"] + 1,
                            "amended_from": src["review_id"], "amend_reason": reason.strip()})
            state["reviews"][new_id] = carried
            self._commit(state, new)["active"] = new_id
        self._mutate(fn)

    # ---------- gates ----------
    def _gate(self, commit_sha):
        if not isinstance(commit_sha, str) or commit_sha.strip() not in self._state["commits"]:
            raise StateError("unknown commit")
        commit = self._state["commits"][commit_sha.strip()]
        if commit["escalated"]:
            raise StateError("commit is in EscalationRequired")
        if commit["active"] is None:
            raise StateError("commit has no active review")
        review = self._state["reviews"][commit["active"]]
        if review["status"] != APPROVED:
            raise StateError(f"active review status is {review['status']}")
        if review["required_unverified"]:
            raise StateError("unresolved required_unverified items")
        return review

    def check_merge(self, commit_sha):
        self._gate(commit_sha)
        return True

    def check_push(self, commit_sha, allow_tier0=False):
        review = self._gate(commit_sha)
        if (review["self_audit"] or review["tier"] == 0) and allow_tier0 is not True:
            raise StateError("tier-0 self-audit approval cannot be pushed")
        return True
