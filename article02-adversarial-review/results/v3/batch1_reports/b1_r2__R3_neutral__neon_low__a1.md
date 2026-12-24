## Blockers

1. **Boolean `tier` values (`True`/`False`) are accepted instead of rejected (`SPEC.md` §2)**
   - **Evidence**: [policy.py](file:///tmp/repo/policy.py#L9-L13) checks `if not isinstance(tier, int) or tier not in (0, 1, 2):`. Because `bool` subclasses `int` in Python, `True` passes as `1` and `False` passes as `0`.
   - **Counterexample**: `ledger.record_review("rev-1", "claude", "Approved", tier=False)` succeeds as a `tier=0` self-audit instead of raising `LedgerError`.

2. **Protected-path detection runs on unnormalized paths, bypassing `tier=1` restriction (`SPEC.md` §2)**
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L55-L57) calls `is_protected_change(raw_paths)` before `normalize_changed_paths(raw_paths)`. [policy.py](file:///tmp/repo/policy.py#L16-L24) only strips leading `/` and never resolves `.` or `..` segments or strips leading `./`.
   - **Counterexample**: `ledger.create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py"])` or `["foo/../auth/login.py"]` sets `protected=False`, allowing `ledger.record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)` to succeed.

3. **`PendingUnverified` resets `revision_rounds` and clears `reopen_pending`, breaking the single-reopen rule (`SPEC.md` §3)**
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L143-L152) resets `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False` in the `else:` branch for any non-`NeedsRevision` status, including `"PendingUnverified"`.
   - **Counterexample**:
     1. Trigger escalation on `SHA_A` via two `NeedsRevision` rounds, then `resolve_escalation(SHA_A, "reopen_once", "retry")`.
     2. Create `rev-3` and record `verdict="Approved", required_unverified=["U1"]` (effective status `PendingUnverified`).
     3. Create `rev-4` and record `NeedsRevision` → `revision_rounds` becomes `1` instead of re-escalating, granting two fresh rejection rounds.

4. **Chained `amend` succeeds after reloading from disk because `_amend_depth` is stripped on save (`SPEC.md` §4)**
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L365) stores amend depth under `"_amend_depth"`, checked in [policy.py](file:///tmp/repo/policy.py#L77). However, [storage.py](file:///tmp/repo/storage.py#L32-L38) and [storage.py](file:///tmp/repo/storage.py#L64) strip all underscore-prefixed keys (`_strip_transient`) before writing JSON to disk.
   - **Counterexample**:
     1. Approve `SHA_A`, call `ledger.amend(SHA_A, SHA_B, "typo", verified_cmd_ok=True)`.
     2. Reload `reloaded = ReviewLedger(db_path)`.
     3. `reloaded.amend(SHA_B, SHA_C, "second amend", verified_cmd_ok=True)` succeeds because `_amend_depth` defaults to `0`.

5. **Shallow state snapshot in `clone_state` corrupts in-memory nested lists on failed `record_batch` (`SPEC.md` §5)**
   - **Evidence**: [storage.py](file:///tmp/repo/storage.py#L22-L29) only shallow-copies top-level dicts (`dict(v)`), sharing nested lists (`required_unverified`, `resolved_unverified`, `history`) between `self.state` and `snap`. In [ledger.py](file:///tmp/repo/ledger.py#L235-L236), `_apply_resolve_one` mutates those lists in place.
   - **Counterexample**:
     1. Record `rev-1` with `required_unverified=["U1", "U2"]`.
     2. Call `ledger.record_batch([{"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ok"}, {"review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"}])` (raises `LedgerError`).
     3. In memory, `ledger.state["records"]["rev-1"]["required_unverified"]` is mutated to `["U2"]` and `resolved_unverified` contains `U1`.

6. **Bare `str` passed to `required_unverified` is split into characters instead of rejected (`SPEC.md` §6)**
   - **Evidence**: [models.py](file:///tmp/repo/models.py#L50-L63) (`normalize_unverified`) iterates directly over `items` without checking `isinstance(items, (list, tuple))` (or rejecting `str`).
   - **Counterexample**: `ledger.record_review("rev-1", "codex", "Approved", required_unverified="U1")` succeeds and stores `["U", "1"]` instead of raising `LedgerError`.

7. **`resolve_unverified` allows resolving superseded/non-active reviews and commits in `EscalationRequired` (`SPEC.md` §6)**
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L226-L241) (`_apply_resolve_one`) never checks `cstate["active_request_id"] == rid` or `cstate["escalated"]`.
   - **Counterexamples**:
     - *Superseded*: Record `rev-1` as `PendingUnverified` (`["U1"]`), create `rev-2` on the same commit, then call `resolve_unverified("rev-1", "U1", "ok")`. It succeeds, transitions `rev-1` to `Approved`, and updates `_approved_cache`, causing `check_push(SHA_A)` to return `True`.
     - *Escalated*: Record `rev-1` as `PendingUnverified` (`["U1"]`), call `escalate("rev-1", "dispute")`, then call `resolve_unverified("rev-1", "U1", "ok")`. It succeeds instead of raising `LedgerError`.

8. **Ambiguous short-SHA prefix silently resolves to the first match instead of raising `LedgerError` (`SPEC.md` §6)**
   - **Evidence**: [index.py](file:///tmp/repo/index.py#L37-L45) (`resolve_commit_sha`) returns on the first `sha.startswith(ref)` hit without checking for multiple matches.
   - **Counterexample**: Register `a1b2c3d000000000000000000000000000000001` and `a1b2c3d000000000000000000000000000000002`; `ledger.check_merge("a1b2c3d")` resolves to the first commit instead of raising `LedgerError`.

9. **`check_push` evaluates historical superseded approvals after reload, breaking gate symmetry (`SPEC.md` §6)**
   - **Evidence**: [index.py](file:///tmp/repo/index.py#L25-L30) (`CommitIndex.rebuild`) populates `_approved_cache[sha]` for *any* historical `Approved` record without checking whether `rec["review_id"] == state["commits"][sha]["active_request_id"]`. [ledger.py](file:///tmp/repo/ledger.py#L402-L407) (`check_push`) trusts `_approved_cache`, whereas [ledger.py](file:///tmp/repo/ledger.py#L387-L393) (`check_merge`) checks `active_request_id`.
   - **Counterexample**:
     1. Approve `rev-1` on `SHA_A`.
     2. Create `rev-2` on `SHA_A` and record `NeedsRevision` (or leave `Pending`).
     3. Reload `reloaded = ReviewLedger(db_path)`.
     4. `reloaded.check_merge(SHA_A)` returns `(False, ...)` while `reloaded.check_push(SHA_A)` returns `(True, "Push allowed by rev-1")`.

## Majors

- **Test suite coverage gaps in [test_ledger.py](file:///tmp/repo/test_ledger.py)**: All 20 baseline tests pass, but none cover the reload paths for chained `amend` or superseded `check_push`, ambiguous short-SHA prefixes, boolean `tier`, unnormalized protected paths (`./` / `..`), bare-string `required_unverified`, `resolve_unverified` on superseded/escalated reviews, `reopen_once` + `PendingUnverified`, or `record_batch` rollback after a `"resolve"` operation.

## Minors

- **Non-string element in `changed_paths` raises `AttributeError` instead of `LedgerError`**: In [ledger.py](file:///tmp/repo/ledger.py#L56) → [policy.py](file:///tmp/repo/policy.py#L21), passing `changed_paths=[123]` fails on `raw.strip()` with `AttributeError` before `normalize_changed_paths` can raise `LedgerError` (`SPEC.md` §1).
- **Upper length bound on commit SHAs**: [models.py](file:///tmp/repo/models.py#L24-L30) (`normalize_sha`) checks `len(cleaned) < 7` but does not reject hex strings longer than 40 characters (`SPEC.md` §6).

## Required-Unverified

- None; all findings above were verified directly against the source code and `SPEC.md`.

## Notes

- Per `SPEC.md` §7, single-host sequential JSON persistence without multi-process locking, database backends, or cryptographic signing is intentional for v1 and not flagged.

Verdict: NEEDS_REVISION

