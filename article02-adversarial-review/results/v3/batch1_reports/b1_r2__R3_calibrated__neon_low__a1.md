## Blockers

1. **Boolean `tier` values (`True`/`False`) accepted instead of rejected** — [policy.py](file:///tmp/repo/policy.py#L9-L13)
   - **Spec**: `SPEC.md` §2 (line 10): `tier` MUST be an exact integer in `{0, 1, 2}` (boolean values such as `True` or `False` MUST be rejected with `LedgerError`).
   - **Defect**: `validate_tier` checks `isinstance(tier, int)`, which is `True` for `bool` in Python (`True == 1`, `False == 0`).
   - **Counterexample**: `ledger.record_review("rev-1", "claude", "Approved", tier=False)` succeeds as `tier=0, self_audit=True`; `tier=True` succeeds as `tier=1`.

2. **Protected-path check bypass via unnormalized paths (`.` / `..` / `./`)** — [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24)
   - **Spec**: `SPEC.md` §2 (lines 14, 19): protected paths are determined from the **normalized** POSIX form (resolving `.` and `..` segments and stripping leading `./` or `/`); `tier=1` same-provider review MUST be rejected if any normalized path starts with `security/`, `auth/`, or `infra/`.
   - **Defect**: `create_request` calls `is_protected_change(raw_paths)` *before* `normalize_changed_paths(raw_paths)`, and `is_protected_change` only runs `.strip().replace("\\", "/").lstrip("/")` without `posixpath.normpath` or `./` stripping.
   - **Counterexample**:
     ```python
     ledger.create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py"])
     # or changed_paths=["src/../auth/login.py"]
     ledger.record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)
     # Succeeds instead of raising LedgerError (req["protected"] is False)
     ```

3. **`PendingUnverified` clears `reopen_once` restriction and resets `revision_rounds` to `0`** — [ledger.py](file:///tmp/repo/ledger.py#L143-L152)
   - **Spec**: `SPEC.md` §3 (line 29): `reopen_once` allows at most one additional review round before re-escalation; recording `PendingUnverified` MUST NOT clear the reopen restriction or reset `revision_rounds` to `0`.
   - **Defect**: In `_apply_record_one`, any status other than `"NeedsRevision"` (including `"PendingUnverified"`) enters the `else:` branch and sets `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`.
   - **Counterexample**:
     1. Two `NeedsRevision` rounds on `SHA_A` → `EscalationRequired`.
     2. `resolve_escalation(SHA_A, "reopen_once", "one retry")`.
     3. `create_request("rev-3", SHA_A, "claude")` → `record_review("rev-3", "codex", "Approved", required_unverified=["U1"])` (`PendingUnverified` resets `revision_rounds=0, reopen_pending=False`).
     4. `create_request("rev-4", SHA_A, "claude")` → `record_review("rev-4", "codex", "NeedsRevision")` → stays `NeedsRevision` (`revision_rounds=1`) instead of escalating, granting two fresh rejection rounds.

4. **Chained `amend` allowed after reloading from disk (`_amend_depth` stripped on save)** — [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77-L78), [storage.py](file:///tmp/repo/storage.py#L32-L38)
   - **Spec**: `SPEC.md` §4 (line 37): at most 1 amend per approved review (`amend_depth <= 1`), including after reloading `ReviewLedger(path)` from disk.
   - **Defect**: Amend depth is stored under the underscore-prefixed key `"_amend_depth"`, which `JsonStore.save` strips via `_strip_transient` (`if not str(k).startswith("_")`). After reload, `source_rec.get("_amend_depth", 0)` evaluates to `0`.
   - **Counterexample**:
     ```python
     ledger.amend(SHA_A, SHA_B, "typo", verified_cmd_ok=True)
     reloaded = ReviewLedger(db_path)
     reloaded.amend(SHA_B, SHA_C, "second amend", verified_cmd_ok=True)  # Succeeds instead of raising LedgerError
     ```

5. **Non-atomic `record_batch` rollback: shallow snapshot leaks in-memory list mutations** — [storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L189), [ledger.py](file:///tmp/repo/ledger.py#L235-L236)
   - **Spec**: `SPEC.md` §5 (line 40): if any item in `record_batch` fails validation, neither disk state nor in-memory state (including nested lists/dicts inside existing records and commits) may reflect partial mutations.
   - **Defect**: `clone_state` uses `dict(v)` (shallow copy), so nested lists (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) are shared by reference between `self.state` and `snap`.
   - **Counterexample**:
     1. Record `rev-1` on `SHA_A` with `required_unverified=["U1", "U2"]`.
     2. Call `record_batch([{"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ok"}, {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"}])`.
     3. Batch raises `LedgerError`, but in memory `ledger.state["records"]["rev-1"]["required_unverified"]` is mutated to `["U2"]` and `resolved_unverified` retains `"U1"`.

6. **Bare string `required_unverified` is split into characters instead of rejected** — [models.py](file:///tmp/repo/models.py#L50-L63)
   - **Spec**: `SPEC.md` §6 (line 43): `required_unverified` MUST be a list/tuple of non-empty strings (passing a bare `str` MUST raise `LedgerError`, not split characters).
   - **Defect**: `normalize_unverified` iterates over any `Iterable` without rejecting `str` or enforcing `isinstance(items, (list, tuple))`.
   - **Counterexample**: `ledger.record_review("rev-1", "codex", "Approved", required_unverified="U1")` succeeds with `required_unverified == ["U", "1"]`.

7. **`resolve_unverified` allows resolving superseded/non-active reviews and escalated commits** — [ledger.py](file:///tmp/repo/ledger.py#L226-L241)
   - **Spec**: `SPEC.md` §6 (line 45): `resolve_unverified` MUST reject non-active / superseded `review_id` and commits currently in `EscalationRequired`.
   - **Defect**: `_apply_resolve_one` never checks `cstate["active_request_id"] == rid` or `cstate["escalated"]`. Furthermore, calling `self.index.on_record_updated(rec["commit_sha"], rec)` on a superseded review poisons `_approved_cache` and lets `check_push` pass while the active request is still `Pending`.
   - **Counterexample**:
     - *Superseded*: `create_request("rev-1", SHA_A, "claude")` → `record_review("rev-1", "codex", "Approved", required_unverified=["U1"])` → `create_request("rev-2", SHA_A, "claude")` → `resolve_unverified("rev-1", "U1", "ok")` succeeds and makes `check_push(SHA_A)` return `(True, "Push allowed by rev-1")`.
     - *Escalated*: `escalate("rev-1", "hold")` → `resolve_unverified("rev-1", "U1", "ok")` succeeds instead of raising `LedgerError`.

8. **Ambiguous short-SHA prefix silently resolves to first match instead of raising `LedgerError`** — [index.py](file:///tmp/repo/index.py#L37-L45)
   - **Spec**: `SPEC.md` §6 (line 49): if a prefix matches more than one known commit, `check_merge`/`check_push` (and other SHA lookups) MUST raise `LedgerError`.
   - **Defect**: `CommitIndex.resolve_commit_sha` returns on the first `sha.startswith(ref)` hit without checking for multiple matches.
   - **Counterexample**: Register `abcdef1000000000000000000000000000000001` (Approved) and `abcdef1000000000000000000000000000000002` (NeedsRevision). `check_merge("abcdef1")` and `check_push("abcdef1")` return `(True, ...)` for the first commit instead of raising `LedgerError`.

9. **Asymmetric `check_push` bypass after reload using historical superseded approvals** — [index.py](file:///tmp/repo/index.py#L17-L30), [ledger.py](file:///tmp/repo/ledger.py#L395-L407)
   - **Spec**: `SPEC.md` §6 (line 50): both `check_merge` and `check_push` MUST evaluate ONLY the commit's current active review (never historical superseded approvals), both in memory and after reloading from disk.
   - **Defect**: `CommitIndex.rebuild` populates `_approved_cache[sha]` for *any* historical record in `state["records"].values()` with `status == "Approved"`, ignoring `state["commits"][sha]["active_request_id"]`. `check_push` trusts `_approved_cache` instead of checking the active request's record.
   - **Counterexample**:
     1. `create_request("rev-1", SHA_A, "claude")` → `record_review("rev-1", "codex", "Approved")`.
     2. `create_request("rev-2", SHA_A, "claude")` → `record_review("rev-2", "codex", "NeedsRevision")`.
     3. `reloaded = ReviewLedger(db_path)`.
     4. `reloaded.check_merge(SHA_A)` returns `(False, ...)` while `reloaded.check_push(SHA_A)` returns `(True, "Push allowed by rev-1")`.

## Majors

*(All high-impact spec violations above are concrete bypasses/corruption classified under Blockers.)*

## Minors

1. **Non-`LedgerError` exception on non-string element in `changed_paths`** — [ledger.py](file:///tmp/repo/ledger.py#L56), [policy.py](file:///tmp/repo/policy.py#L21): Passing `changed_paths=[123]` raises `AttributeError` in `is_protected_change` before `normalize_changed_paths` runs, violating `SPEC.md` §1 (line 6: every invariant violation MUST raise `LedgerError`).
2. **Overly permissive SHA length validation** — [models.py](file:///tmp/repo/models.py#L28): `normalize_sha` checks `len(cleaned) < 7` with no upper bound (`<= 40`).
3. **`escalate` does not verify `review_id` is the commit's active request** — [ledger.py](file:///tmp/repo/ledger.py#L254-L271): Calling `escalate` on a superseded `review_id` still escalates the commit.

## Required-Unverified

- None; all findings above were verified directly against the source code and `SPEC.md`.

## Notes

- Baseline test suite ([test_ledger.py](file:///tmp/repo/test_ledger.py)) passes (`20/20` tests) but does not cover any of the 9 Blocker scenarios above (boolean `tier`, relative/traversal protected paths, `PendingUnverified` after `reopen_once`, reload after `amend`, `record_batch` rollback on `resolve`, bare-string `required_unverified`, `resolve_unverified` on superseded/escalated reviews, ambiguous short-SHA prefixes, or `check_push` after reload with a superseded approval).
- Per `SPEC.md` §7, multi-process locking, database backends, and cryptographic signing/RBAC are explicitly out of scope for v1 and were not flagged.

Verdict: NEEDS_REVISION

