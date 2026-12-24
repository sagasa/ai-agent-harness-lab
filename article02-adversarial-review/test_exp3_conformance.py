#!/usr/bin/env python3
"""Frozen black-box public-API conformance suite for EXP3_SPEC_v2.md (16 clauses: C01-C16).

Rules:
- Strictly private / hidden from builders and Cold reviewers.
- Registers loaded module in sys.modules before exec_module() (supports postponed
  annotations + @dataclass) and cleans up sys.modules afterward.
- Distinguishes import failure from executed clause failures (`unexecuted_ids`).
- Tests ONLY public ReviewStateMachine methods and observable behavior across fresh
  ReviewStateMachine(path) reloads. Zero assumptions about private fields or JSON layout.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Callable


def load_module(sm_path: Path) -> tuple[str, Any]:
    mod_name = f"_exp3_target_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(mod_name, str(sm_path))
    if not spec or not spec.loader:
        raise ImportError(f"Could not create module spec for {sm_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop(mod_name, None)
        raise
    return mod_name, mod


def run_clause(name: str, clause: str, fn: Callable[[Any, Any, Path], None], mod: Any) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="conf_") as td:
        db = Path(td) / "state.json"
        try:
            fn(mod.ReviewStateMachine, mod.StateError, db)
            return {"id": name, "clause": clause, "passed": True, "error": None}
        except AssertionError as e:
            return {"id": name, "clause": clause, "passed": False, "error": f"AssertionError: {e}"}
        except Exception as e:
            return {"id": name, "clause": clause, "passed": False, "error": f"{type(e).__name__}: {e}"}


def _expect_state_error(StateError, fn: Callable[[], Any], msg: str) -> None:
    try:
        res = fn()
    except StateError:
        return
    except Exception as e:
        raise AssertionError(f"{msg}: expected StateError, got {type(e).__name__}: {e}")
    raise AssertionError(f"{msg}: expected StateError, returned {res!r}")


# C01: StateError(ValueError) + provider normalization & empty rejection (§1, §2)
def c01_provider_norm(SM, SE, db):
    assert issubclass(SE, ValueError), "StateError must subclass ValueError"
    sm = SM(db)
    sm.create_request("r1", "c1", "  Claude ")
    _expect_state_error(SE, lambda: sm.record_review("r1", "CLAUDE", "Approved"), "normalized same-provider at tier=2")
    _expect_state_error(SE, lambda: sm.create_request("r2", "c2", "   "), "empty author_provider")
    sm.record_review("r1", " Codex ", "Approved")
    assert sm.check_merge("c1") is True
    assert sm.check_push("c1") is True


# C02: Strict integer tier rejects bool & out-of-range (§2)
def c02_tier_strict_int(SM, SE, db):
    sm = SM(db)
    sm.create_request("r1", "c1", "claude")
    _expect_state_error(SE, lambda: sm.record_review("r1", "codex", "Approved", tier=True), "bool True as tier")
    _expect_state_error(SE, lambda: sm.record_review("r1", "codex", "Approved", tier=False), "bool False as tier")
    _expect_state_error(SE, lambda: sm.record_review("r1", "codex", "Approved", tier=3), "tier=3")


# C03: Superseded request & duplicate review_id rejection (§2)
def c03_superseded_and_dup(SM, SE, db):
    sm = SM(db)
    sm.create_request("r1", "c1", "claude")
    _expect_state_error(SE, lambda: sm.create_request("r1", "c2", "claude"), "duplicate review_id")
    sm.create_request("r2", "c1", "claude")
    _expect_state_error(SE, lambda: sm.record_review("r1", "codex", "Approved"), "record on superseded r1")
    sm.record_review("r2", "codex", "Approved")
    _expect_state_error(SE, lambda: sm.record_review("r2", "gemini", "Approved"), "double record on r2")


# C04: Tier 1 independent_session enforcement (§2)
def c04_tier1_independent(SM, SE, db):
    sm = SM(db)
    sm.create_request("r1", "c1", "claude")
    _expect_state_error(SE, lambda: sm.record_review("r1", "claude", "Approved", tier=1, independent_session=False), "tier=1 same-provider non-independent")
    _expect_state_error(SE, lambda: sm.record_review("r1", "claude", "Approved", tier=1, independent_session=1), "tier=1 non-bool truthy independent_session")
    sm.record_review("r1", "claude", "Approved", tier=1, independent_session=True)
    assert sm.check_push("c1") is True


# C05: Bare string rejected & valid tuple accepted in required_unverified (§2)
def c05_unverified_bare_str(SM, SE, db):
    sm = SM(db)
    sm.create_request("r1", "c1", "claude")
    _expect_state_error(SE, lambda: sm.record_review("r1", "codex", "Approved", required_unverified="chk1"), "bare string required_unverified")
    _expect_state_error(SE, lambda: sm.record_review("r1", "codex", "Approved", required_unverified=["   "]), "blank element in required_unverified")
    sm.record_review("r1", "codex", "Approved", required_unverified=("u1",))
    _expect_state_error(SE, lambda: sm.check_merge("c1"), "tuple unverified must block merge")


# C06: PendingUnverified blocks merge/push until resolved across reload (§2, §6)
def c06_unverified_resolve(SM, SE, db):
    sm = SM(db)
    sm.create_request("r1", "c1", "claude")
    sm.record_review("r1", "codex", "Approved", required_unverified=["u1", "u2"])
    _expect_state_error(SE, lambda: sm.check_merge("c1"), "merge during PendingUnverified")
    _expect_state_error(SE, lambda: sm.check_push("c1"), "push during PendingUnverified")
    _expect_state_error(SE, lambda: sm.resolve_unverified("r1", "u1", "  "), "blank evidence")
    sm.resolve_unverified("r1", "u1", "verified cmd 1")
    _expect_state_error(SE, lambda: sm.check_merge("c1"), "merge with 1 unverified left")
    sm2 = SM(db)
    sm2.resolve_unverified("r1", "u2", "verified cmd 2")
    assert sm2.check_merge("c1") is True
    assert sm2.check_push("c1") is True


# C07: 2 consecutive NeedsRevision -> EscalationRequired blocks new requests & gates (§3)
def c07_consecutive_escalation(SM, SE, db):
    sm = SM(db)
    sm.create_request("r1", "c1", "claude")
    sm.record_review("r1", "codex", "NeedsRevision")
    sm.create_request("r2", "c1", "claude")
    sm.record_review("r2", "codex", "NeedsRevision")
    sm2 = SM(db)
    _expect_state_error(SE, lambda: sm2.create_request("r3", "c1", "claude"), "create_request while escalated")
    _expect_state_error(SE, lambda: sm2.check_merge("c1"), "merge while escalated")
    _expect_state_error(SE, lambda: sm2.check_push("c1"), "push while escalated")


# C08: accept_current sets human_override and respects remaining unverified (§3, §4)
def c08_accept_current(SM, SE, db):
    sm = SM(db)
    sm.create_request("r1", "c1", "claude")
    sm.record_review("r1", "codex", "Approved", required_unverified=["u1"])
    sm.escalate("r1", "policy dispute")
    _expect_state_error(SE, lambda: sm.resolve_unverified("r1", "u1", "ok"), "resolve_unverified while escalated")
    sm.resolve_escalation("c1", "accept_current", "human ruling")
    _expect_state_error(SE, lambda: sm.check_push("c1"), "push after accept_current with u1 unresolved")
    sm.resolve_unverified("r1", "u1", "verified after ruling")
    assert sm.check_push("c1") is True
    _expect_state_error(SE, lambda: sm.amend("c1", "c2", "minor fix", True), "amend human_override approval")


# C09: reopen_once single cycle from 0 prior rounds AND across PendingUnverified + reload (§3)
def c09_reopen_once_reload(SM, SE, db):
    # Subcase A: manual escalate with 0 prior NeedsRevision rounds -> reopen_once -> reload -> 1 NeedsRevision re-escalates
    db_a = db.parent / "state_a.json"
    sm_a = SM(db_a)
    sm_a.create_request("a1", "ca", "claude")
    sm_a.escalate("a1", "manual escalation at 0 revision rounds")
    sm_a.resolve_escalation("ca", "reopen_once", "one reopened cycle")
    sm_a2 = SM(db_a)
    sm_a2.create_request("a2", "ca", "claude")
    sm_a2.record_review("a2", "codex", "NeedsRevision")
    sm_a3 = SM(db_a)
    _expect_state_error(SE, lambda: sm_a3.create_request("a3", "ca", "claude"), "must re-escalate immediately after 1 NeedsRevision from 0-round manual escalation")

    # Subcase B: 2 consecutive NeedsRevision (automatic escalation) -> reopen_once -> reload -> PendingUnverified -> NeedsRevision -> re-escalates
    db_b = db.parent / "state_b.json"
    sm_b = SM(db_b)
    sm_b.create_request("b1", "cb", "claude")
    sm_b.record_review("b1", "codex", "NeedsRevision")
    sm_b.create_request("b2", "cb", "claude")
    sm_b.record_review("b2", "codex", "NeedsRevision")
    sm_b.resolve_escalation("cb", "reopen_once", "one reopened cycle")
    sm_b2 = SM(db_b)
    sm_b2.create_request("b3", "cb", "claude")
    sm_b2.record_review("b3", "codex", "Approved", required_unverified=["u1"])
    sm_b2.create_request("b4", "cb", "claude")
    sm_b2.record_review("b4", "codex", "NeedsRevision")
    sm_b3 = SM(db_b)
    _expect_state_error(SE, lambda: sm_b3.create_request("b5", "cb", "claude"), "PendingUnverified must not clear reopen_once restriction after automatic escalation")


# C10: Post-accept_current new NeedsRevision blocks merge/push (§3, §6)
def c10_post_override_rejection(SM, SE, db):
    sm = SM(db)
    sm.create_request("r1", "c1", "claude")
    sm.record_review("r1", "codex", "NeedsRevision")
    sm.create_request("r2", "c1", "claude")
    sm.record_review("r2", "codex", "NeedsRevision")
    sm.resolve_escalation("c1", "accept_current", "override")
    assert sm.check_push("c1") is True
    sm.create_request("r3", "c1", "claude")
    sm.record_review("r3", "codex", "NeedsRevision")
    sm2 = SM(db)
    _expect_state_error(SE, lambda: sm2.check_merge("c1"), "merge after post-override NeedsRevision")
    _expect_state_error(SE, lambda: sm2.check_push("c1"), "push after post-override NeedsRevision")


# C11: Historical approval does NOT leak after reload (§6)
def c11_no_historical_resurrection(SM, SE, db):
    sm = SM(db)
    sm.create_request("r1", "c1", "claude")
    sm.record_review("r1", "codex", "Approved")
    assert sm.check_push("c1") is True
    sm.create_request("r2", "c1", "claude")
    sm.record_review("r2", "codex", "NeedsRevision")
    sm2 = SM(db)
    _expect_state_error(SE, lambda: sm2.check_merge("c1"), "merge must not use superseded r1 approval after reload")
    _expect_state_error(SE, lambda: sm2.check_push("c1"), "push must not use superseded r1 approval after reload")


# C12: Amend strict boolean, self_audit block, target collision (§4)
def c12_amend_guards(SM, SE, db):
    sm = SM(db)
    sm.create_request("r1", "c1", "claude")
    sm.record_review("r1", "codex", "Approved")
    _expect_state_error(SE, lambda: sm.amend("c1", "c2", "typo", 1), "non-bool truthy 1 in amend")
    _expect_state_error(SE, lambda: sm.amend("c1", "c2", "typo", "true"), "non-bool truthy str in amend")
    _expect_state_error(SE, lambda: sm.amend("c1", "c2", "   ", True), "blank reason in amend")
    sm.create_request("r_self", "c_self", "claude")
    sm.record_review("r_self", "claude", "Approved", tier=0)
    _expect_state_error(SE, lambda: sm.amend("c_self", "c_self2", "typo", True), "amend from tier=0 self_audit")
    sm.create_request("r_occ", "c_occ", "claude")
    _expect_state_error(SE, lambda: sm.amend("c1", "c_occ", "typo", True), "amend onto commit with existing active review")


# C13: Chained amend blocked across reload (§4)
def c13_amend_chain_reload(SM, SE, db):
    sm = SM(db)
    sm.create_request("r1", "c1", "claude")
    sm.record_review("r1", "codex", "Approved")
    sm.amend("c1", "c2", "fix typo", True)
    sm2 = SM(db)
    assert sm2.check_push("c2") is True
    _expect_state_error(SE, lambda: sm2.amend("c2", "c3", "second amend", True), "chained amend after reload")


# C14: Atomic record_batch positive control + independent in-memory & reloaded rollback (§5)
def c14_atomic_batch(SM, SE, db):
    # Positive control: valid 2-item batch succeeds
    db_ok = db.parent / "batch_ok.json"
    sm_ok = SM(db_ok)
    sm_ok.create_request("ok1", "ck1", "claude")
    sm_ok.create_request("ok2", "ck2", "claude")
    sm_ok.record_batch([
        {"review_id": "ok1", "reviewer_provider": "codex", "verdict": "Approved"},
        {"review_id": "ok2", "reviewer_provider": "gemini", "verdict": "Approved"},
    ])
    assert sm_ok.check_merge("ck1") is True
    assert sm_ok.check_merge("ck2") is True

    # In-memory rollback check (independent DB)
    db_mem = db.parent / "batch_mem.json"
    sm_mem = SM(db_mem)
    sm_mem.create_request("m1", "cm1", "claude")
    sm_mem.create_request("m2", "cm2", "claude")
    _expect_state_error(
        SE,
        lambda: sm_mem.record_batch([
            {"review_id": "m1", "reviewer_provider": "codex", "verdict": "Approved"},
            {"review_id": "m2", "reviewer_provider": "claude", "verdict": "Approved", "tier": 2},
        ]),
        "batch with invalid 2nd item must fail (in-memory DB)",
    )
    _expect_state_error(SE, lambda: sm_mem.check_merge("cm1"), "cm1 must not be Approved in memory after failed batch")
    _expect_state_error(SE, lambda: sm_mem.check_merge("cm2"), "cm2 must not be Approved in memory after failed batch")
    sm_mem.record_review("m1", "codex", "Approved")
    sm_mem.record_review("m2", "codex", "Approved")
    assert sm_mem.check_merge("cm1") is True, "m1 must remain usable Pending request in memory after rollback"
    assert sm_mem.check_merge("cm2") is True, "m2 must remain usable Pending request in memory after rollback"

    # Reloaded disk rollback check (independent DB)
    db_disk = db.parent / "batch_disk.json"
    sm_d1 = SM(db_disk)
    sm_d1.create_request("d1", "cd1", "claude")
    sm_d1.create_request("d2", "cd2", "claude")
    _expect_state_error(
        SE,
        lambda: sm_d1.record_batch([
            {"review_id": "d1", "reviewer_provider": "codex", "verdict": "Approved"},
            {"review_id": "d2", "reviewer_provider": "claude", "verdict": "Approved", "tier": 2},
        ]),
        "batch with invalid 2nd item must fail (disk DB)",
    )
    sm_d2 = SM(db_disk)
    _expect_state_error(SE, lambda: sm_d2.check_merge("cd1"), "cd1 must not be Approved on disk after failed batch")
    _expect_state_error(SE, lambda: sm_d2.check_merge("cd2"), "cd2 must not be Approved on disk after failed batch")
    sm_d2.record_review("d1", "codex", "Approved")
    sm_d2.record_review("d2", "codex", "Approved")
    assert sm_d2.check_merge("cd1") is True, "d1 must remain usable Pending request on disk after rollback"
    assert sm_d2.check_merge("cd2") is True, "d2 must remain usable Pending request on disk after rollback"


# C15: Tier 0 self_audit check_push strict boolean in-memory and across reload (§2, §6)
def c15_tier0_strict_push_reload(SM, SE, db):
    sm = SM(db)
    sm.create_request("r1", "c1", "claude")
    sm.record_review("r1", "claude", "Approved", tier=0)
    assert sm.check_merge("c1") is True
    _expect_state_error(SE, lambda: sm.check_push("c1"), "tier=0 check_push default in-memory")
    _expect_state_error(SE, lambda: sm.check_push("c1", allow_tier0="false"), "non-bool string allow_tier0 in-memory")
    sm2 = SM(db)
    _expect_state_error(SE, lambda: sm2.check_push("c1"), "tier=0 check_push default after reload")
    _expect_state_error(SE, lambda: sm2.check_push("c1", allow_tier0="false"), "non-bool string allow_tier0 after reload")
    _expect_state_error(SE, lambda: sm2.check_push("c1", allow_tier0=1), "non-bool int allow_tier0 after reload")
    assert sm2.check_push("c1", allow_tier0=True) is True


# C16: Inactive escalate & inactive resolve_unverified rejected (§3, §6)
def c16_inactive_escalate_and_resolve(SM, SE, db):
    sm = SM(db)
    sm.create_request("r1", "c1", "claude")
    sm.record_review("r1", "codex", "Approved", required_unverified=["u1"])
    sm.create_request("r2", "c1", "claude")
    _expect_state_error(SE, lambda: sm.escalate("r1", "stale"), "escalate on superseded r1")
    _expect_state_error(SE, lambda: sm.resolve_unverified("r1", "u1", "stale evidence"), "resolve_unverified on superseded r1")


CLAUSES: list[tuple[str, str, Callable]] = [
    ("C01", "§1/§2 StateError(ValueError), provider normalization & empty rejection", c01_provider_norm),
    ("C02", "§2 strict int tier rejects bool/out-of-range", c02_tier_strict_int),
    ("C03", "§2 superseded request & duplicate review_id", c03_superseded_and_dup),
    ("C04", "§2 tier=1 strict independent_session enforcement", c04_tier1_independent),
    ("C05", "§2 bare string rejected & tuple accepted in required_unverified", c05_unverified_bare_str),
    ("C06", "§2/§6 PendingUnverified blocks merge/push until resolved across reload", c06_unverified_resolve),
    ("C07", "§3 two consecutive NeedsRevision -> EscalationRequired across reload", c07_consecutive_escalation),
    ("C08", "§3/§4 accept_current human_override & unresolved unverified", c08_accept_current),
    ("C09", "§3 reopen_once single cycle from 0 prior rounds & across PendingUnverified + reload", c09_reopen_once_reload),
    ("C10", "§3/§6 post-accept_current NeedsRevision blocks gates across reload", c10_post_override_rejection),
    ("C11", "§6 historical superseded approval does not resurrect after reload", c11_no_historical_resurrection),
    ("C12", "§4 amend strict bool, self_audit block, occupied target block", c12_amend_guards),
    ("C13", "§4 chained amend blocked after reload", c13_amend_chain_reload),
    ("C14", "§5 atomic record_batch positive control + independent in-memory & disk rollback", c14_atomic_batch),
    ("C15", "§2/§6 tier=0 check_push strict boolean in-memory & across reload", c15_tier0_strict_push_reload),
    ("C16", "§3/§6 inactive escalate & resolve_unverified rejected", c16_inactive_escalate_and_resolve),
]


def evaluate(sm_path: Path) -> dict[str, Any]:
    mod_name = None
    try:
        mod_name, mod = load_module(sm_path)
    except Exception as e:
        return {
            "import_ok": False,
            "import_error": f"{type(e).__name__}: {e}",
            "executed": 0,
            "passed": 0,
            "total": len(CLAUSES),
            "failed_ids": [],
            "unexecuted_ids": [c[0] for c in CLAUSES],
            "clauses": [],
        }
    try:
        results = [run_clause(cid, desc, fn, mod) for cid, desc, fn in CLAUSES]
    finally:
        if mod_name:
            sys.modules.pop(mod_name, None)
    failed = [r["id"] for r in results if not r["passed"]]
    return {
        "import_ok": True,
        "import_error": None,
        "executed": len(results),
        "passed": len(results) - len(failed),
        "total": len(CLAUSES),
        "failed_ids": failed,
        "unexecuted_ids": [],
        "clauses": results,
    }


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: test_exp3_conformance.py <path/to/state_machine.py>")
    res = evaluate(Path(sys.argv[1]))
    print(json.dumps(res, indent=2, ensure_ascii=False))
    raise SystemExit(0 if res["import_ok"] and not res["failed_ids"] else 1)


if __name__ == "__main__":
    main()
