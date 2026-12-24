## Blockers

### 1. `check_push` bypasses active-review check after reload or rollback (stale historical approval cached)
- **Evidence**: [index.py](file:///tmp/repo/index.py#L17-L30), [ledger.py](file:///tmp/repo/ledger.py#L395-L407)
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L50) — both gates MUST evaluate ONLY the commit's current active review, both in memory and after reloading from disk.
- **Root Cause**: `CommitIndex.rebuild()` iterates over all historical records in `state["records"].values()` and populates `_approved_cache[sha]` for any record with `status == "Approved"` and empty `required_unverified`, without checking whether that record is the commit's `active_request_id`. `check_push()` trusts `_approved_cache[sha]` instead of looking up `cstate["active_request_id"]`.
- **Reproduction**:
  1. `ledger.create_request("rev-1", SHA_A, "claude")`
  2. `ledger.record_review("rev-1", "codex", "Approved")`
  3. `ledger.create_request("rev-2", SHA_A, "claude")` (supersedes `rev-1`; `rev-2` is `Pending`)
  4. `ledger.record_review("rev-2", "codex", "NeedsRevision")`
  5. Reload: `reloaded = ReviewLedger(db_path)` (or trigger any failed mutation in memory that calls `self.index.rebuild(self.state)`).
  6. `reloaded.check_merge(SHA_A)` returns `(False, ...)` while `reloaded.check_push(SHA_A)` returns `(True, "Push allowed by rev-1")`.

### 2. Chained `amend` bypass after reload (`_amend_depth` stripped on save)
- **Evidence**: [storage.py](file:///tmp/repo/storage.py#L32-L38), [storage.py](file:///tmp/repo/storage.py#L64), [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77-L78)
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L37) — chained amend MUST raise `LedgerError`, including after reloading `ReviewLedger(path)` from disk.
- **Root Cause**: `amend()` stores depth in `"_amend_depth"`, but `JsonStore.save()` runs `_strip_transient(state)`, which drops all keys starting with `"_"`. On reload, `source_record.get("_amend_depth", 0)` is `0`, allowing unlimited chained amends.
- **Reproduction**:
  1. `ledger.create_request("rev-1", SHA_A, "claude")`
  2. `ledger.record_review("rev-1", "codex", "Approved")`
  3. `ledger.amend(SHA_A, SHA_B, "Fix typo", verified_cmd_ok=True)`
  4. `reloaded = ReviewLedger(db_path)`
  5. `reloaded.amend(SHA_B, SHA_C, "Second amend", verified_cmd_ok=True)` — succeeds instead of raising `LedgerError`.

### 3. Protected-path check bypassed via `.` / `..` path traversal in `tier=1` same-provider reviews
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24)
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L14), [SPEC.md](file:///tmp/repo/SPEC.md#L19) — protected paths are evaluated on the **normalized** POSIX path (resolving `.` and `..` and stripping leading `./` or `/`).
- **Root Cause**: `create_request()` calls `is_protected_change(raw_paths)` *before* `normalize_changed_paths(raw_paths)`, and `is_protected_change()` only calls `.strip().replace("\\", "/").lstrip("/")` without `posixpath.normpath()`.
- **Reproduction**:
  1. `ledger.create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py"])` or `changed_paths=["src/../auth/login.py"]`
  2. `ledger.record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)` — succeeds instead of raising `LedgerError`.

### 4. `validate_tier` accepts booleans (`True` as `tier=1`, `False` as `tier=0`)
- **Evidence**: [policy.py](file:///tmp/repo/policy.py#L9-L13)
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L10) — `tier` MUST be an exact integer in `{0, 1, 2}` (boolean values such as `True` or `False` MUST be rejected with `LedgerError`).
- **Root Cause**: `isinstance(tier, int)` is `True` for `bool` in Python (`isinstance(True, int) == True`, `False == 0`, `True == 1`).
- **Reproduction**:
  1. `ledger.create_request("rev-1", SHA_A, "claude")`
  2. `ledger.record_review("rev-1", "claude", "Approved", tier=False)` — succeeds as `tier=0` (`self_audit=True`) instead of raising `LedgerError`.
  3. Similarly `tier=True` succeeds as `tier=1`.

### 5. `record_batch` is NOT atomic in memory (shallow `clone_state` corrupts nested lists on rollback)
- **Evidence**: [storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L185-L224), [ledger.py](file:///tmp/repo/ledger.py#L235-L236)
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L40) — if any item in `record_batch` fails, NEITHER disk state NOR in-memory state (including nested lists/dicts inside existing records and commits) may reflect partial mutations.
- **Root Cause**: `clone_state()` uses `dict(v)` (shallow copy), so nested lists (`required_unverified`, `resolved_unverified`, `history`) are shared between `self.state` and `snap`. In-place `.remove()`/`.append()` mutations survive rollback.
- **Reproduction**:
  1. `ledger.create_request("rev-1", SHA_A, "claude")`
  2. `ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1"])`
  3. Call `ledger.record_batch([{"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ok"}, {"review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"}])` — raises `LedgerError`.
  4. Inspect `ledger.state["records"]["rev-1"]`: `required_unverified` is now `[]` and `resolved_unverified` contains `U1`, while `status` rolled back to `"PendingUnverified"`. The record is now corrupted in memory (cannot pass `check_merge` and cannot resolve `U1` again).

### 6. `resolve_unverified` allows resolving superseded/non-active reviews and escalated commits
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L226-L241)
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L44-L45) — `resolve_unverified` MUST reject non-active / superseded `review_id` and commits currently in `EscalationRequired`.
- **Root Cause**: `_apply_resolve_one()` never checks `cstate["active_request_id"] == rid` or `cstate["escalated"]`. Worse, when the last item is resolved on a superseded review, it calls `self.index.on_record_updated(rec["commit_sha"], rec)`, which overwrites `_approved_cache[sha]` and causes `check_push(sha)` to pass even though the active request is `Pending` or `NeedsRevision`.
- **Reproduction**:
  1. `ledger.create_request("rev-1", SHA_A, "claude")`
  2. `ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1"])`
  3. `ledger.create_request("rev-2", SHA_A, "claude")` (`rev-1` is now superseded)
  4. `ledger.resolve_unverified("rev-1", "U1", "done")` — succeeds instead of raising `LedgerError`, and `ledger.check_push(SHA_A)` now returns `(True, "Push allowed by rev-1")`.
  5. Similarly, calling `ledger.escalate("rev-1", "reason")` followed by `ledger.resolve_unverified("rev-1", "U1", "done")` succeeds instead of raising `LedgerError`.

### 7. `reopen_once` restriction bypassed by recording `PendingUnverified`
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L143-L152)
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L29) — recording `PendingUnverified` MUST NOT clear the reopen restriction or reset `revision_rounds` back to `0`.
- **Root Cause**: The `else:` branch at [ledger.py](file:///tmp/repo/ledger.py#L150-L152) resets `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False` for *any* status other than `"NeedsRevision"`, including `"PendingUnverified"`.
- **Reproduction**:
  1. Trigger escalation on `SHA_A` (2 `NeedsRevision` rounds), then `ledger.resolve_escalation(SHA_A, "reopen_once", "one try")`.
  2. `ledger.create_request("rev-3", SHA_A, "claude")`
  3. `ledger.record_review("rev-3", "codex", "PendingUnverified", required_unverified=["U1"])` (resets `revision_rounds=0`, `reopen_pending=False`).
  4. `ledger.create_request("rev-4", SHA_A, "claude")`
  5. `rec = ledger.record_review("rev-4", "codex", "NeedsRevision")` — `rec["status"]` is `"NeedsRevision"` instead of `"EscalationRequired"`, granting a fresh second rejection round.

### 8. Ambiguous short-SHA prefixes silently match the first commit instead of raising `LedgerError`
- **Evidence**: [index.py](file:///tmp/repo/index.py#L37-L45)
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L49) — if a prefix matches more than one known commit, MUST raise `LedgerError`.
- **Root Cause**: `resolve_commit_sha()` returns on the first `sha.startswith(ref)` match without checking for additional matches.
- **Reproduction**:
  1. Register `SHA_1 = "abcdef1000000000000000000000000000000001"` (Approved) and `SHA_2 = "abcdef1999999999999999999999999999999992"` (Pending).
  2. `ledger.check_merge("abcdef1")` and `ledger.check_push("abcdef1")` return `(True, ...)` for `SHA_1` instead of raising `LedgerError`.

### 9. `normalize_unverified` accepts a bare `str` and splits it into characters
- **Evidence**: [models.py](file:///tmp/repo/models.py#L50-L63)
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L43) — `required_unverified` MUST be a list/tuple of non-empty strings (passing a bare `str` MUST raise `LedgerError`, not split characters).
- **Root Cause**: `normalize_unverified()` does not check `isinstance(items, (list, tuple))` (nor reject `str`).
- **Reproduction**:
  1. `ledger.create_request("rev-1", SHA_A, "claude")`
  2. `rec = ledger.record_review("rev-1", "codex", "Approved", required_unverified="U1")` — succeeds with `rec["required_unverified"] == ["U", "1"]` instead of raising `LedgerError`.

---

## Majors

### 1. Non-`LedgerError` exceptions raised on invalid input types
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L21), [models.py](file:///tmp/repo/models.py#L47), [models.py](file:///tmp/repo/models.py#L56)
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L6) — every invariant violation MUST raise `LedgerError(ValueError)`.
- **Root Cause**:
  - Passing a non-string element in `changed_paths` (e.g., `[123]`) causes `is_protected_change()` to raise `AttributeError: 'int' object has no attribute 'strip'`.
  - Passing a non-iterable `changed_paths` (e.g., `123`) or `required_unverified` (e.g., `123`) raises `TypeError` instead of `LedgerError`.

### 2. `escalate()` does not verify that `review_id` is the commit's active request
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L254-L275)
- **Root Cause**: Calling `escalate()` with a stale/superseded `review_id` escalates the commit and mutates the superseded request/record status rather than rejecting the stale `review_id`.

---

## Minors

### 1. `normalize_sha` does not enforce maximum length (40 hex chars)
- **Evidence**: [models.py](file:///tmp/repo/models.py#L24-L30)
- **Details**: `len(cleaned) < 7` rejects too-short SHAs, but a 41+ char hex string is accepted as a valid SHA.

### 2. `amend()` does not mark an existing `Pending` request on `new_commit_sha` as `Superseded`
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L367-L371)
- **Details**: Unlike `create_request()` ([ledger.py](file:///tmp/repo/ledger.py#L67-L69)), `amend()` overwrites `new_cstate["active_request_id"]` without transitioning a prior `Pending` request on `new_commit_sha` to `"Superseded"`.

---

Verdict: NEEDS_REVISION

