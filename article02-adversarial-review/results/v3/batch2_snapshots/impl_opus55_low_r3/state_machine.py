"""Review state machine with atomic JSON persistence (stdlib only)."""
import copy
import json
import os
import tempfile
from pathlib import Path

VERDICTS = ("Approved", "NeedsRevision", "PendingUnverified")
ACTIVE_STATUSES = ("Pending", "Approved", "NeedsRevision", "PendingUnverified")
ESCALATED = "EscalationRequired"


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


def _unverified(value):
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise StateError("required_unverified must be None, list or tuple")
    out = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise StateError("required_unverified items must be non-empty strings")
        out.append(item.strip())
    return out


class ReviewStateMachine:
    def __init__(self, path):
        self.path = Path(path)
        self.state = {"reviews": {}, "commits": {}}
        if self.path.exists():
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict) or not isinstance(data.get("reviews"), dict) \
                    or not isinstance(data.get("commits"), dict):
                raise StateError("corrupt state file")
            self.state = data

    # ---- persistence -------------------------------------------------
    def _save(self, state):
        directory = self.path.parent if str(self.path.parent) else Path(".")
        fd, tmp = tempfile.mkstemp(dir=str(directory), prefix=".tmp-", suffix=".json")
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
        work = copy.deepcopy(self.state)
        result = fn(work)
        self._save(work)
        self.state = work
        return result

    # ---- helpers -----------------------------------------------------
    @staticmethod
    def _active_review(st, review_id):
        if not isinstance(review_id, str):
            raise StateError("review_id must be a string")
        rev = st["reviews"].get(review_id)
        if rev is None:
            raise StateError(f"unknown review_id {review_id!r}")
        commit = st["commits"].get(rev["commit_sha"])
        if commit is None or commit["active"] != review_id:
            raise StateError(f"review {review_id!r} is not the active review")
        return rev, commit

    def status(self, commit_sha):
        commit = self.state["commits"].get(commit_sha)
        if commit is None:
            return None
        if commit["escalated"]:
            return ESCALATED
        if commit["active"] is None:
            return None
        return self.state["reviews"][commit["active"]]["status"]

    def get_review(self, review_id):
        rev = self.state["reviews"].get(review_id)
        return copy.deepcopy(rev) if rev else None

    def get_commit(self, commit_sha):
        c = self.state["commits"].get(commit_sha)
        return copy.deepcopy(c) if c else None

    # ---- API ---------------------------------------------------------
    def create_request(self, review_id, commit_sha, author_provider):
        rid = _nonempty_str(review_id, "review_id")
        sha = _nonempty_str(commit_sha, "commit_sha")
        author = _provider(author_provider, "author_provider")

        def op(st):
            if rid in st["reviews"]:
                raise StateError(f"duplicate review_id {rid!r}")
            commit = st["commits"].setdefault(
                sha, {"active": None, "escalated": False, "revision_rounds": 0, "reopened": False})
            if commit["escalated"]:
                raise StateError(f"commit {sha!r} is in EscalationRequired")
            prev = commit["active"]
            if prev is not None and st["reviews"][prev]["status"] in ACTIVE_STATUSES:
                st["reviews"][prev]["status"] = "Superseded"
            st["reviews"][rid] = {
                "review_id": rid, "commit_sha": sha, "author_provider": author,
                "reviewer_provider": None, "status": "Pending", "recorded": False,
                "required_unverified": [], "tier": None, "self_audit": False,
                "human_override": False, "amend_depth": 0,
            }
            commit["active"] = rid
        self._mutate(op)

    def _apply_review(self, st, review_id, reviewer_provider, verdict,
                      required_unverified=None, tier=2, independent_session=True):
        if verdict not in VERDICTS or not isinstance(verdict, str):
            raise StateError(f"invalid verdict {verdict!r}")
        reviewer = _provider(reviewer_provider, "reviewer_provider")
        items = _unverified(required_unverified)
        tier = _tier(tier)
        rev, commit = self._active_review(st, review_id)
        if rev["recorded"] or rev["status"] != "Pending":
            raise StateError(f"review {review_id!r} already recorded")
        if commit["escalated"]:
            raise StateError("commit is in EscalationRequired")
        same = rev["author_provider"] == reviewer
        self_audit = False
        if tier == 2:
            if same:
                raise StateError("tier 2 requires distinct providers")
        elif tier == 1:
            if not isinstance(independent_session, bool):
                raise StateError("independent_session must be a bool")
            if same and independent_session is not True:
                raise StateError("tier 1 same-provider requires independent_session=True")
        else:
            self_audit = True
        status = verdict
        if verdict == "Approved" and items:
            status = "PendingUnverified"
        rev.update({"reviewer_provider": reviewer, "status": status, "recorded": True,
                    "required_unverified": items, "tier": tier, "self_audit": self_audit})
        if status == "NeedsRevision":
            commit["revision_rounds"] += 1
            if commit["reopened"] or commit["revision_rounds"] >= 2:
                commit["escalated"] = True
        elif status == "Approved":
            commit["revision_rounds"] = 0
            commit["reopened"] = False

    def record_review(self, review_id, reviewer_provider, verdict,
                      required_unverified=None, tier=2, independent_session=True):
        self._mutate(lambda st: self._apply_review(
            st, review_id, reviewer_provider, verdict, required_unverified, tier,
            independent_session))

    def record_batch(self, items):
        if not isinstance(items, list):
            raise StateError("items must be a list")
        allowed = {"review_id", "reviewer_provider", "verdict", "required_unverified",
                   "tier", "independent_session"}

        def op(st):
            for item in items:
                if not isinstance(item, dict):
                    raise StateError("batch items must be dicts")
                missing = {"review_id", "reviewer_provider", "verdict"} - item.keys()
                if missing:
                    raise StateError(f"batch item missing keys {sorted(missing)}")
                if set(item) - allowed:
                    raise StateError(f"unknown keys {sorted(set(item) - allowed)}")
                self._apply_review(
                    st, item["review_id"], item["reviewer_provider"], item["verdict"],
                    item.get("required_unverified"), item.get("tier", 2),
                    item.get("independent_session", True))
        self._mutate(op)

    def escalate(self, review_id, reason):
        _nonempty_str(reason, "reason")

        def op(st):
            _rev, commit = self._active_review(st, review_id)
            commit["escalated"] = True
        self._mutate(op)

    def resolve_escalation(self, commit_sha, decision, note):
        _nonempty_str(note, "note")
        if decision not in ("accept_current", "reopen_once"):
            raise StateError(f"invalid decision {decision!r}")

        def op(st):
            commit = st["commits"].get(commit_sha) if isinstance(commit_sha, str) else None
            if commit is None or not commit["escalated"]:
                raise StateError("commit is not in EscalationRequired")
            commit["escalated"] = False
            if decision == "accept_current":
                rev = st["reviews"][commit["active"]]
                rev["human_override"] = True
                rev["recorded"] = True
                rev["status"] = "PendingUnverified" if rev["required_unverified"] else "Approved"
                commit["reopened"] = False
                if rev["status"] == "Approved":
                    commit["revision_rounds"] = 0
            else:
                commit["reopened"] = True
        self._mutate(op)

    def resolve_unverified(self, review_id, item_id, evidence):
        _nonempty_str(evidence, "evidence")

        def op(st):
            rev, commit = self._active_review(st, review_id)
            if commit["escalated"]:
                raise StateError("commit is in EscalationRequired")
            if not isinstance(item_id, str) or item_id not in rev["required_unverified"]:
                raise StateError(f"item {item_id!r} is not unresolved")
            rev["required_unverified"].remove(item_id)
            if not rev["required_unverified"] and rev["status"] == "PendingUnverified":
                rev["status"] = "Approved"
                commit["reopened"] = False
                commit["revision_rounds"] = 0
        self._mutate(op)

    def amend(self, old_commit_sha, new_commit_sha, reason, verified_cmd_ok):
        if not isinstance(verified_cmd_ok, bool) or verified_cmd_ok is not True:
            raise StateError("verified_cmd_ok must be True")
        _nonempty_str(reason, "reason")
        old = _nonempty_str(old_commit_sha, "old_commit_sha")
        new = _nonempty_str(new_commit_sha, "new_commit_sha")
        if old == new:
            raise StateError("new_commit_sha must differ from old_commit_sha")

        def op(st):
            oc = st["commits"].get(old)
            if oc is None or oc["escalated"] or oc["active"] is None:
                raise StateError("old commit is not Approved")
            src = st["reviews"][oc["active"]]
            if src["status"] != "Approved" or src["required_unverified"]:
                raise StateError("old commit is not cleanly Approved")
            if src["self_audit"] or src["tier"] == 0:
                raise StateError("cannot amend tier-0 review")
            if src["human_override"]:
                raise StateError("cannot amend human-override review")
            if src["amend_depth"] >= 1:
                raise StateError("amend chaining is not allowed")
            nc = st["commits"].get(new)
            if nc is not None and (nc["active"] is not None or nc["escalated"]):
                raise StateError("new commit already has an active review")
            new_rid = f"{src['review_id']}@amend:{new}"
            if new_rid in st["reviews"]:
                raise StateError("amend review id collision")
            carried = copy.deepcopy(src)
            carried.update({"review_id": new_rid, "commit_sha": new,
                            "amend_depth": src["amend_depth"] + 1,
                            "amended_from": src["review_id"], "amend_reason": reason.strip()})
            st["reviews"][new_rid] = carried
            st["commits"][new] = {"active": new_rid, "escalated": False,
                                  "revision_rounds": 0, "reopened": False}
            return new_rid
        return self._mutate(op)

    def _check(self, commit_sha):
        if not isinstance(commit_sha, str):
            raise StateError("unknown commit")
        commit = self.state["commits"].get(commit_sha)
        if commit is None or commit["active"] is None:
            raise StateError("unknown commit")
        if commit["escalated"]:
            raise StateError("commit is in EscalationRequired")
        rev = self.state["reviews"][commit["active"]]
        if rev["status"] != "Approved":
            raise StateError(f"commit status is {rev['status']}")
        if rev["required_unverified"]:
            raise StateError("unresolved required_unverified items")
        return rev

    def check_merge(self, commit_sha):
        self._check(commit_sha)
        return True

    def check_push(self, commit_sha, allow_tier0=False):
        rev = self._check(commit_sha)
        if rev["self_audit"] and allow_tier0 is not True:
            raise StateError("tier-0 approval cannot be pushed")
        return True
