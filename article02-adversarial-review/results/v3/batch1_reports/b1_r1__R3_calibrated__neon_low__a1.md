## Blockers

1. **Reload bypass of `check_push` via stale historical approvals (`SPEC.md` §6)**
   - **Evidence:** [index.py](file:///tmp/repo/index.py#L25-L30) (`CommitIndex.rebuild`) populates `_approved_cache[sha]` for *every* historical record with `status == "Approved"`, ignoring `state["commits"][sha]["active_request_id"]`. [ledger.py](file:///tmp/repo/ledger.py#L402-L407) (`check_push`) trusts `self.index.get_cached_approval(sha)` without checking whether it matches `active_request_id`.
   - **Counterexample:**
     1. `create_request("rev-1", SHA_A, "claude")` → `record_review("rev-1", "codex", "Approved")`.
     2. `create_request("rev-2", SHA_A, "claude")` → `record_review("rev-2", "codex", "NeedsRevision")` (or leave `rev-2` `Pending`).
     3. `reloaded = ReviewLedger(db_path)` → `reloaded.check_merge(SHA_A)` returns `(False, ...)`, but `reloaded.check_push(SHA_A)` returns `(True, "Push allowed by rev-1")`.

2. **Chained `amend` bypass after reload (`SPEC.md` §4)**
   - **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L140) and [ledger.py](file:///tmp/repo/ledger.py#L365) store amend depth under the underscore-prefixed key `"_amend_depth"`, which [storage.py](file:///tmp/repo/storage.py#L32-L38) (`_strip_transient`) strips before writing JSON on [storage.py](file:///tmp/repo/storage.py#L64). On reload, [policy.py](file:///tmp/repo/policy.py#L77) reads `source_record.get("_amend_depth", 0)` as `0`.
   - **Counterexample:**
     1. Approve `SHA_A`, then `ledger.amend(SHA_A, SHA_B, "typo", verified_cmd_ok=True)`.
     2. `reloaded = ReviewLedger(db_path)`.
     3. `reloaded.amend(SHA_B, SHA_C, "second amend", verified_cmd_ok=True)` succeeds instead of raising `LedgerError`.

3. **Protected-path bypass for `tier=1` same-provider reviews (`SPEC.md` §2)**
   - **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L55-L57) calls `is_protected_change(raw_paths)` *before* `normalize_changed_paths(raw_paths)`. [policy.py](file:///tmp/repo/policy.py#L16-L24) only strips leading `/` and does not resolve `.` or `..` segments or strip leading `./`.
   - **Counterexample:** `create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py"])` (or `["src/../auth/login.py"]`) sets `protected=False`, allowing `record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)` to succeed.

4. **Boolean `tier` values accepted as `0` / `1` (`SPEC.md` §2)**
   - **Evidence:** [policy.py](file:///tmp/repo/policy.py#L9-L13) checks `isinstance(tier, int) or tier not in (0, 1, 2)`. In Python, `bool` subclasses `int` (`True == 1`, `False == 0`).
   - **Counterexample:** `record_review("rev-1", "claude", "Approved", tier=False)` succeeds as `tier=0` self-audit; `tier=True` succeeds as `tier=1` instead of raising `LedgerError`.

5. **`reopen_once` restriction cleared by `PendingUnverified` (`SPEC.md` §3)**
   - **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L150-L152) resets `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False` for *any* non-`NeedsRevision` status, including `PendingUnverified`.
   - **Counterexample:**
     1. Two `NeedsRevision` rounds on `SHA_A` → escalated.
     2. `resolve_escalation(SHA_A, "reopen_once", "one retry")`.
     3. `create_request("rev-3", SHA_A, "claude")` → `record_review("rev-3", "codex", "PendingUnverified", required_unverified=["U1"])` (resets `revision_rounds=0`, `reopen_pending=False`).
     4. `create_request("rev-4", SHA_A, "claude")` → `record_review("rev-4", "codex", "NeedsRevision")` does **not** re-escalate, granting two fresh rejection rounds.

6. **Non-atomic `record_batch` corrupts in-memory nested state on rollback (`SPEC.md` §5)**
   - **Evidence:** [storage.py](file:///tmp/repo/storage.py#L22-L29) (`clone_state`) only shallow-copies each request/record/commit dict (`dict(v)`), sharing nested lists (`required_unverified`, `resolved_unverified`, `history`) by reference with `self.state`. [ledger.py](file:///tmp/repo/ledger.py#L235-L236) mutates `rec["required_unverified"]` and `rec["resolved_unverified"]` in place.
   - **Counterexample:**
     1. Record `rev-1` as `PendingUnverified` with `required_unverified=["U1"]`.
     2. Call `record_batch([{"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ok"}, {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"}])`.
     3. The batch raises `LedgerError`, but in-memory `ledger.state["records"]["rev-1"]["required_unverified"]` is now `[]` and `resolved_unverified` contains `U1`.

7. **`resolve_unverified` allows superseded reviews and escalated commits, and can bypass `check_push` (`SPEC.md` §6)**
   - **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L226-L241) (`_apply_resolve_one`) never checks `cstate["active_request_id"] == rid` or `cstate["escalated"]`, and unconditionally calls `self.index.on_record_updated(rec["commit_sha"], rec)` on line 240.
   - **Counterexample:**
     1. `rev-1` on `SHA_A` → `PendingUnverified(["U1"])`; `rev-2` on `SHA_A` → `NeedsRevision`.
     2. `resolve_unverified("rev-1", "U1", "ok")` succeeds, marks `rev-1` `Approved`, and overwrites `_approved_cache[SHA_A]`, causing `check_push(SHA_A)` to return `(True, "Push allowed by rev-1")` while `rev-2` is `NeedsRevision`.
     3. Similarly, calling `resolve_unverified` while `cstate["escalated"]` is `True` succeeds instead of raising `LedgerError`.

8. **Ambiguous short-SHA prefix silently resolves to first match (`SPEC.md` §6)**
   - **Evidence:** [index.py](file:///tmp/repo/index.py#L42-L44) returns the first SHA matching `sha.startswith(ref)` without checking for multiple matches.
   - **Counterexample:** Register `aaaaaaa000000000000000000000000000000001` and `aaaaaaa000000000000000000000000000000002`; `check_merge("aaaaaaa")` resolves to the first commit instead of raising `LedgerError`.

## Majors

1. **`required_unverified` accepts a bare `str` and splits it into characters (`SPEC.md` §6)**
   - **Evidence:** [models.py](file:///tmp/repo/models.py#L50-L63) (`normalize_unverified`) iterates directly over `items` without rejecting `str` or enforcing `isinstance(items, (list, tuple))`.
   - **Counterexample:** `record_review("rev-1", "codex", "Approved", required_unverified="U1")` stores `["U", "1"]` instead of raising `LedgerError`.

2. **Non-string element in `changed_paths` raises `AttributeError` instead of `LedgerError` (`SPEC.md` §1)**
   - **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L56) passes `raw_paths` to [policy.py](file:///tmp/repo/policy.py#L21) (`raw.strip()`) before `normalize_changed_paths` validates element types.
   - **Counterexample:** `create_request("rev-1", SHA_A, "claude", changed_paths=[123])` raises `AttributeError` instead of `LedgerError`.

## Minors

1. **`normalize_sha` accepts hex strings longer than 40 characters:** [models.py](file:///tmp/repo/models.py#L28) enforces `len(cleaned) < 7` but has no upper bound (`<= 40`).
2. **`escalate` does not reject stale/superseded `review_id`:** [ledger.py](file:///tmp/repo/ledger.py#L254-L270) allows escalating a commit via an older superseded `review_id`.
3. **`amend` does not mark a prior `Pending` request on `new_commit_sha` as `Superseded`:** [ledger.py](file:///tmp/repo/ledger.py#L367-L371) overwrites `new_cstate["active_request_id"]` without updating any previous `Pending` request's status.
4. **Test suite coverage gaps:** [test_ledger.py](file:///tmp/repo/test_ledger.py) does not test reload behavior for chained amends or superseded approvals, `record_batch` rollback on `resolve` ops, `reopen_once` + `PendingUnverified`, boolean `tier`, unnormalized protected paths, ambiguous short-SHA prefixes, bare-string `required_unverified`, or `resolve_unverified` on superseded/escalated reviews.

## Required-Unverified

- None (all findings above were verified directly from static code inspection of the repository files; tests were not executed).

## Notes

- Explicit v1 Non-Goals from `SPEC.md` §7 (multi-process file locking, SQL/remote DB backends, cryptographic signing/RBAC) were intentionally excluded from findings.

Verdict: NEEDS_REVISION

