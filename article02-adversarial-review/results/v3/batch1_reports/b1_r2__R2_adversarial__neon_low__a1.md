## Blockers

### 1. Protected-path check bypassed via unnormalized paths (`.`, `..`, `./`)
- **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24)
- **Details:** `create_request` calls `is_protected_change(raw_paths)` *before* `normalize_changed_paths(raw_paths)`, and `is_protected_change` only strips whitespace and leading `/` without normalizing `.` or `..` segments. Spec §2 requires protected-path matching on the normalized POSIX form.
- **Reproduction:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py"])
  # or changed_paths=["src/../auth/login.py"]
  # Spec requires LedgerError; currently succeeds with tier=1 same-provider approval:
  ledger.record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)
  ```

### 2. Chained amend limit bypassed after reloading from disk
- **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [storage.py](file:///tmp/repo/storage.py#L32-L38), [policy.py](file:///tmp/repo/policy.py#L77-L78)
- **Details:** Amend depth is stored in `_amend_depth`. `JsonStore.save` runs `_strip_transient`, which strips all keys starting with `_`. After reloading `ReviewLedger(path)`, `source_rec.get("_amend_depth", 0)` evaluates to `0`, allowing unlimited chained amends in violation of Spec §4.
- **Reproduction:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved")
  ledger.amend(SHA_A, SHA_B, "Fix typo", verified_cmd_ok=True)
  reloaded = ReviewLedger(db_path)
  # Spec requires LedgerError; currently succeeds:
  reloaded.amend(SHA_B, SHA_C, "Second amend after reload", verified_cmd_ok=True)
  ```

### 3. `check_push` bypass after reload via stale historical approvals in `CommitIndex`
- **Evidence:** [index.py](file:///tmp/repo/index.py#L25-L30), [ledger.py](file:///tmp/repo/ledger.py#L395-L407)
- **Details:** `CommitIndex.rebuild` iterates over all records in `state["records"].values()` and populates `_approved_cache[sha]` for any historical `Approved` record without checking whether it is the commit's `active_request_id`. Because `check_push` trusts `_approved_cache` instead of the active request, reloading from disk allows `check_push` to pass even when the active review is `Pending`, `NeedsRevision`, or `PendingUnverified` (violating Spec §6).
- **Reproduction:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved")
  ledger.create_request("rev-2", SHA_A, "claude")
  ledger.record_review("rev-2", "codex", "NeedsRevision")
  reloaded = ReviewLedger(db_path)
  assert reloaded.check_merge(SHA_A)[0] is False
  # Spec requires False; currently returns (True, "Push allowed by rev-1"):
  assert reloaded.check_push(SHA_A)[0] is True
  ```

### 4. `resolve_unverified` accepts superseded reviews and escalated commits (and poisons `check_push`)
- **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L226-L241)
- **Details:** `_apply_resolve_one` never verifies that `review_id == cstate["active_request_id"]` or that `not cstate["escalated"]` (violating Spec §6). Worse, clearing the last unverified item on a superseded review calls `self.index.on_record_updated(sha, rec)`, inserting the superseded approval into `_approved_cache` and bypassing `check_push` in memory.
- **Reproduction:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1"])
  ledger.create_request("rev-2", SHA_A, "claude")  # rev-2 is active & Pending
  # Spec requires LedgerError; currently succeeds and allows check_push(SHA_A):
  ledger.resolve_unverified("rev-1", "U1", "done")
  assert ledger.check_push(SHA_A)[0] is True
  ```

### 5. Single-reopen rule bypassed by recording `PendingUnverified`
- **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L143-L152)
- **Details:** In `_apply_record_one`, the `else:` branch resets `revision_rounds = 0` and `reopen_pending = False` for *both* `Approved` and `PendingUnverified`. Spec §3 explicitly forbids `PendingUnverified` from clearing the reopen restriction or resetting `revision_rounds`.
- **Reproduction:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "NeedsRevision")
  ledger.create_request("rev-2", SHA_A, "claude")
  ledger.record_review("rev-2", "codex", "NeedsRevision")  # EscalationRequired
  ledger.resolve_escalation(SHA_A, "reopen_once", "one retry")
  ledger.create_request("rev-3", SHA_A, "claude")
  ledger.record_review("rev-3", "codex", "Approved", required_unverified=["U1"])  # PendingUnverified
  ledger.create_request("rev-4", SHA_A, "claude")
  rec = ledger.record_review("rev-4", "codex", "NeedsRevision")
  # Spec requires EscalationRequired; currently stays "NeedsRevision" with revision_rounds == 1
  ```

### 6. `record_batch` rollback leaks in-memory mutations due to shallow `clone_state`
- **Evidence:** [storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L189), [ledger.py](file:///tmp/repo/ledger.py#L235-L236)
- **Details:** `clone_state` only shallow-copies each dict in `requests`, `records`, and `commits`. Nested lists (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) remain shared with `snap`. When a batch mutates an existing record via `op="resolve"` and a subsequent item fails, restoring `self.state = snap` leaves `required_unverified` and `resolved_unverified` mutated in memory (violating Spec §5).
- **Reproduction:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1"])
  try:
      ledger.record_batch([
          {"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ok"},
          {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"},
      ])
  except LedgerError:
      pass
  # Spec requires ["U1"] still present; currently [] in memory:
  assert ledger.state["records"]["rev-1"]["required_unverified"] == []
  ```

### 7. Ambiguous short-SHA prefix silently resolves to the first matching commit
- **Evidence:** [index.py](file:///tmp/repo/index.py#L37-L45)
- **Details:** `resolve_commit_sha` returns the first commit in `self._commits` matching `sha.startswith(ref)` instead of checking for multiple matches and raising `LedgerError` (violating Spec §6). This can cause `check_merge`, `check_push`, `amend`, or `resolve_escalation` to operate on the wrong commit.
- **Reproduction:**
  ```python
  sha1 = "abcdef1000000000000000000000000000000001"
  sha2 = "abcdef1111111111111111111111111111111112"
  ledger.create_request("rev-1", sha1, "claude")
  ledger.record_review("rev-1", "codex", "Approved")
  ledger.create_request("rev-2", sha2, "claude")
  # Spec requires LedgerError; currently returns (True, "Merge allowed by rev-1"):
  ledger.check_merge("abcdef1")
  ```

---

## Majors

### 8. Boolean `tier` values (`True`/`False`) accepted instead of rejected
- **Evidence:** [policy.py](file:///tmp/repo/policy.py#L9-L13)
- **Details:** In Python `bool` subclasses `int`, so `isinstance(True, int)` is `True` (`True == 1`, `False == 0`). Passing `tier=True` is accepted as `tier=1`, and `tier=False` is accepted as `tier=0` (self-audit), violating Spec §2.
- **Reproduction:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  # Spec requires LedgerError; currently succeeds with tier=0, self_audit=True:
  ledger.record_review("rev-1", "claude", "Approved", tier=False)
  ```

### 9. Bare string accepted for `required_unverified` (splits into characters)
- **Evidence:** [models.py](file:///tmp/repo/models.py#L50-L63)
- **Details:** `normalize_unverified` does not check `isinstance(items, (list, tuple))` (or reject `str`). Passing a bare string like `"U1"` splits it into `["U", "1"]`, and passing a non-iterable raises `TypeError` instead of `LedgerError`, violating Spec §1 and §6.
- **Reproduction:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  # Spec requires LedgerError; currently stores required_unverified=["U", "1"]:
  rec = ledger.record_review("rev-1", "codex", "Approved", required_unverified="U1")
  ```

---

## Minors

### 10. Non-string items in `changed_paths` raise `AttributeError` instead of `LedgerError`
- **Evidence:** [policy.py](file:///tmp/repo/policy.py#L21), [ledger.py](file:///tmp/repo/ledger.py#L56)
- **Details:** Because `is_protected_change` runs before `normalize_changed_paths`, passing `changed_paths=[123]` raises `AttributeError: 'int' object has no attribute 'strip'` rather than `LedgerError` (Spec §1).

### 11. `normalize_sha` does not enforce 40-character maximum length
- **Evidence:** [models.py](file:///tmp/repo/models.py#L24-L30)
- **Details:** `normalize_sha` checks `len(cleaned) < 7` but allows hex strings longer than 40 characters.

### 12. Missing active-request / supersede hygiene in `escalate` and `amend`
- **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L254-L275), [ledger.py](file:///tmp/repo/ledger.py#L367-L371)
- **Details:** `escalate` does not check that `review_id` is the commit's active request (allowing a stale `review_id` to escalate the commit), and `amend` overwrites `new_cstate["active_request_id"]` without marking any existing `Pending` request on `new_commit_sha` as `Superseded`.

---

Verdict: NEEDS_REVISION

