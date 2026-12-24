## Blockers

1. **Boolean values accepted for `tier` (`True` → `1`, `False` → `0`)** — [policy.py](file:///tmp/repo/policy.py#L9-L13)
   - **Spec violation**: §2 requires `tier` to be an exact integer in `{0, 1, 2}` and explicitly rejects `True`/`False` with `LedgerError`.
   - **Cause**: `isinstance(tier, int)` is `True` for `bool` in Python (`bool` subclasses `int`), so `tier=False` is accepted as `tier=0` (self-audit) and `tier=True` as `tier=1`.
   - **Repro**:
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "claude", "Approved", tier=False)  # succeeds as tier=0
     ```

2. **Protected-path check bypassed via `.` / `..` / `./` path traversal** — [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24)
   - **Spec violation**: §2 requires protected-path detection on the **normalized** POSIX path (resolving `.` and `..` and stripping leading `./` or `/`).
   - **Cause**: `create_request` calls `is_protected_change(raw_paths)` *before* `normalize_changed_paths(raw_paths)`, and `is_protected_change` only runs `.strip().replace("\\", "/").lstrip("/")` without `posixpath.normpath`.
   - **Repro**:
     ```python
     ledger.create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py"])
     # or changed_paths=["foo/../auth/login.py"]
     # protected is stored as False, allowing tier=1 same-provider approval:
     ledger.record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)
     ```

3. **Chained `amend` bypass after reloading from disk** — [ledger.py](file:///tmp/repo/ledger.py#L365), [storage.py](file:///tmp/repo/storage.py#L32-L35), [policy.py](file:///tmp/repo/policy.py#L77-L78)
   - **Spec violation**: §4 requires at most 1 amend per approved review (`amend_depth <= 1`), explicitly including after reloading `ReviewLedger(path)` from disk.
   - **Cause**: `amend()` tracks depth in `"_amend_depth"`, but `JsonStore.save()` calls `_strip_transient()`, which strips all underscore-prefixed keys before persisting. After reload, `source_rec.get("_amend_depth", 0)` resets to `0`.
   - **Repro**:
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "codex", "Approved")
     ledger.amend(SHA_A, SHA_B, "first amend", verified_cmd_ok=True)
     reloaded = ReviewLedger(db_path)
     reloaded.amend(SHA_B, SHA_C, "chained amend", verified_cmd_ok=True)  # succeeds instead of raising LedgerError
     ```

4. **`record_batch` rollback is non-atomic due to shallow `clone_state`** — [storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L189-L224), [ledger.py](file:///tmp/repo/ledger.py#L235-L236)
   - **Spec violation**: §5 requires that on batch failure, neither disk state nor in-memory state (including nested lists/dicts inside existing records and commits) may reflect partial mutations.
   - **Cause**: `clone_state` only does `{k: dict(v) ...}`, leaving nested lists (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) shared by reference between `snap` and `self.state`.
   - **Repro**:
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1", "U2"])
     try:
         ledger.record_batch([
             {"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ok"},
             {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"},
         ])
     except LedgerError:
         pass
     # In-memory state is corrupted: "U1" was removed from required_unverified and added to resolved_unverified
     ```

5. **`check_push` bypass via historical/superseded approvals after reload (or after any rollback)** — [index.py](file:///tmp/repo/index.py#L25-L30), [ledger.py](file:///tmp/repo/ledger.py#L402-L407)
   - **Spec violation**: §6 requires both `check_merge` and `check_push` to evaluate ONLY the commit's current active review, both in memory and after reloading from disk.
   - **Cause**: `CommitIndex.rebuild()` populates `_approved_cache[sha]` for *any* historical `Approved` record in `state["records"]` without checking if it is `state["commits"][sha]["active_request_id"]`. `check_push` trusts `_approved_cache` instead of checking the active review.
   - **Repro**:
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "codex", "Approved")
     ledger.create_request("rev-2", SHA_A, "claude")
     ledger.record_review("rev-2", "codex", "NeedsRevision")
     reloaded = ReviewLedger(db_path)
     reloaded.check_merge(SHA_A)  # (False, ...)
     reloaded.check_push(SHA_A)   # (True, "Push allowed by rev-1") -> BYPASS
     ```

6. **Ambiguous short-SHA prefix silently returns first match instead of raising `LedgerError`** — [index.py](file:///tmp/repo/index.py#L37-L45)
   - **Spec violation**: §6 requires raising `LedgerError` if a prefix matches more than one known commit.
   - **Cause**: `resolve_commit_sha` returns immediately on the first `sha.startswith(ref)` match without checking for additional matches.
   - **Repro**:
     ```python
     sha1 = "a1b2c3d000000000000000000000000000000001"
     sha2 = "a1b2c3d000000000000000000000000000000002"
     ledger.create_request("rev-1", sha1, "claude")
     ledger.record_review("rev-1", "codex", "Approved")
     ledger.create_request("rev-2", sha2, "claude")
     ledger.check_merge("a1b2c3d")  # returns (True, ...) instead of raising LedgerError
     ```

7. **`required_unverified` accepts a bare `str` and splits it into characters** — [models.py](file:///tmp/repo/models.py#L50-L63)
   - **Spec violation**: §6 requires `required_unverified` to be a list/tuple of non-empty strings and explicitly forbids accepting a bare `str`.
   - **Cause**: `normalize_unverified` iterates over `items` without checking `isinstance(items, (list, tuple))` (or rejecting `str`).
   - **Repro**:
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     rec = ledger.record_review("rev-1", "codex", "Approved", required_unverified="U1")
     # rec["required_unverified"] == ["U", "1"] instead of raising LedgerError
     ```

8. **`resolve_unverified` does not reject superseded `review_id` or `EscalationRequired` commits** — [ledger.py](file:///tmp/repo/ledger.py#L226-L241)
   - **Spec violation**: §6 requires `resolve_unverified` to reject non-active/superseded `review_id` and commits currently in `EscalationRequired`.
   - **Cause**: `_apply_resolve_one` never checks `cstate["active_request_id"] != rid` or `cstate["escalated"]`. Worse, resolving the last item on a superseded `PendingUnverified` review calls `self.index.on_record_updated(...)`, poisoning `_approved_cache` and allowing `check_push` to pass.
   - **Repro**:
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1"])
     ledger.create_request("rev-2", SHA_A, "claude")  # rev-1 is now superseded
     ledger.resolve_unverified("rev-1", "U1", "done")  # succeeds and enables check_push(SHA_A)
     ```

9. **`PendingUnverified` after `reopen_once` resets `revision_rounds` and `reopen_pending`, bypassing the Single Reopen Rule** — [ledger.py](file:///tmp/repo/ledger.py#L143-L152)
   - **Spec violation**: §3 explicitly states that recording `PendingUnverified` MUST NOT clear the reopen restriction or reset `revision_rounds` back to `0`.
   - **Cause**: In `_apply_record_one`, the `else:` branch (lines 150–152) executes for both `"Approved"` and `"PendingUnverified"`, resetting `revision_rounds = 0` and `reopen_pending = False`.
   - **Repro**:
     ```python
     ledger.create_request("rev-1", SHA_A, "claude"); ledger.record_review("rev-1", "codex", "NeedsRevision")
     ledger.create_request("rev-2", SHA_A, "claude"); ledger.record_review("rev-2", "codex", "NeedsRevision")
     ledger.resolve_escalation(SHA_A, "reopen_once", "one last chance")
     ledger.create_request("rev-3", SHA_A, "claude")
     ledger.record_review("rev-3", "codex", "Approved", required_unverified=["U1"])  # PendingUnverified resets counters
     ledger.create_request("rev-4", SHA_A, "claude")
     rec = ledger.record_review("rev-4", "codex", "NeedsRevision")
     # rec["status"] == "NeedsRevision" instead of "EscalationRequired"
     ```

---

## Majors

1. **`escalate()` accepts stale/superseded `review_id`** — [ledger.py](file:///tmp/repo/ledger.py#L254-L275)
   - `escalate` does not verify `cstate.get("active_request_id") == rid`. Calling `escalate` on an old superseded `review_id` still puts the commit into `EscalationRequired`.
2. **`amend()` does not supersede an existing `Pending` request on `new_commit_sha` or clear `reopen_pending`** — [ledger.py](file:///tmp/repo/ledger.py#L335-L374)
   - If `new_commit_sha` already has an active `Pending` request, `amend` overwrites `active_request_id` without transitioning the previous request's status to `"Superseded"`. It also leaves `reopen_pending` untouched if previously set.

---

## Minors

1. **Non-`LedgerError` exceptions on invalid input types** — [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L21), [models.py](file:///tmp/repo/models.py#L56)
   - Spec §1 requires invariant violations to raise `LedgerError`. Passing `changed_paths=123` raises `TypeError`, `changed_paths=[123]` raises `AttributeError` in `is_protected_change`, and `required_unverified=123` raises `TypeError`.
2. **`normalize_sha` accepts hex strings longer than 40 characters** — [models.py](file:///tmp/repo/models.py#L24-L30)
   - Spec §6 specifies a full 40-char SHA or prefix (`>= 7` hex chars), but `normalize_sha` has no upper bound (`len(cleaned) > 40`).

Verdict: NEEDS_REVISION

