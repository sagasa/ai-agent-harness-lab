## Blockers

### 1. Chained-amend limit (`amend_depth <= 1`) is bypassed after reload (and `_`-prefixed `review_id`s vanish on save)
- **Evidence**: [storage.py](file:///tmp/repo/storage.py#L32-L38), [storage.py](file:///tmp/repo/storage.py#L64), [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77-L78)
- **Spec violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L37) (§4 rule 4: chained amend on `new_commit_sha` MUST raise `LedgerError`, including after reloading `ReviewLedger(path)` from disk).
- **Root cause**: `amend()` stores depth in `"_amend_depth"`, and `check_amend_eligibility()` checks `source_record.get("_amend_depth", 0) >= 1`, ignoring persisted `"amended_from"`. However, `JsonStore.save()` passes the entire state through `_strip_transient()`, which recursively deletes every dict key starting with `"_"`. After reload, `_amend_depth` defaults back to `0`.
  - **Collateral state corruption**: Because `_strip_transient()` filters *all* dicts recursively (including `state["requests"]` and `state["records"]`), any valid `review_id` starting with `"_"` (e.g., `"_rev1"`) is silently dropped on save while remaining in `commits[sha]["active_request_id"]`, causing a subsequent `create_request` after reload to crash with `KeyError` at [ledger.py](file:///tmp/repo/ledger.py#L68).
- **Minimal counterexample**:
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved")
  ledger.amend(SHA_A, SHA_B, "typo", verified_cmd_ok=True)
  reloaded = ReviewLedger(db_path)
  reloaded.amend(SHA_B, SHA_C, "chained", verified_cmd_ok=True)  # Succeeds; must raise LedgerError
  ```

### 2. Reload (and rollback) index rebuild poisons `check_push` with historical superseded approvals
- **Evidence**: [index.py](file:///tmp/repo/index.py#L17-L30), [ledger.py](file:///tmp/repo/ledger.py#L395-L407), and rollback `self.index.rebuild(self.state)` calls (e.g., [ledger.py](file:///tmp/repo/ledger.py#L87), [ledger.py](file:///tmp/repo/ledger.py#L182), [ledger.py](file:///tmp/repo/ledger.py#L223))
- **Spec violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L4) & [SPEC.md](file:///tmp/repo/SPEC.md#L50) (§1, §6: symmetric `check_merge`/`check_push` gates MUST evaluate ONLY the commit's current active review, never historical superseded approvals, both in memory and after reload).
- **Root cause**: `CommitIndex.rebuild()` iterates over all historical records in `state["records"].values()` and inserts any `Approved` record into `self._approved_cache[sha]` without verifying `rec["review_id"] == state["commits"][sha]["active_request_id"]`. Meanwhile, `check_push()` trusts `self.index.get_cached_approval(sha)` instead of resolving `active_request_id` (unlike `check_merge()`). Triggering `rebuild()`—either via `ReviewLedger(path)` reload OR via any unrelated failing operation in the same process—causes `check_push()` to pass on a commit whose active review is `Pending`, `NeedsRevision`, or `PendingUnverified`.
- **Minimal counterexample**:
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved")
  ledger.create_request("rev-2", SHA_A, "claude")
  ledger.record_review("rev-2", "codex", "NeedsRevision")
  reloaded = ReviewLedger(db_path)
  reloaded.check_merge(SHA_A)  # (False, "Active review rev-2 is NeedsRevision")
  reloaded.check_push(SHA_A)   # (True, "Push allowed by rev-1")  <-- BYPASS
  # Same bypass happens in-memory on `ledger` after any failed call (e.g. duplicate review_id).
  ```

### 3. Shallow `clone_state()` breaks atomic `record_batch()` rollback and corrupts nested in-memory lists
- **Evidence**: [storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L189-L224), [ledger.py](file:///tmp/repo/ledger.py#L235-L236) (also affects `cstate["history"].append(...)` on save failure at [ledger.py](file:///tmp/repo/ledger.py#L81) and [ledger.py](file:///tmp/repo/ledger.py#L371))
- **Spec violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L40) (§5: failed `record_batch` MUST NOT leave partial mutations in disk OR in-memory state, explicitly including nested lists/dicts inside existing records and commits).
- **Root cause**: `clone_state()` performs only a 1-level shallow copy (`dict(v)`), so `snap` and `self.state` share references to nested lists (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`). When `_apply_resolve_one()` mutates `rec["required_unverified"].remove(target)` and `rec["resolved_unverified"].append(...)` in place before a later batch item fails, restoring `self.state = snap` retains the mutated lists in memory.
- **Minimal counterexample**:
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1", "U2"])
  try:
      ledger.record_batch([
          {"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ev1"},
          {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"},
      ])
  except LedgerError:
      pass
  # In memory: required_unverified is now ["U2"] and resolved_unverified has U1!
  ledger.resolve_unverified("rev-1", "U2", "ev2")  # Approves commit & persists leaked U1 resolution
  # If only ["U1"] existed, status reverts to "PendingUnverified" while required_unverified is [], wedging the record.
  ```

### 4. Protected-path check runs on unnormalized paths, allowing `tier=1` same-provider bypass via `./` and `..`
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24), vs [models.py](file:///tmp/repo/models.py#L33-L39)
- **Spec violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L14) & [SPEC.md](file:///tmp/repo/SPEC.md#L19) (§2: protected paths MUST be evaluated on the normalized POSIX form resolving `.` and `..` and stripping leading `./` or `/`; `tier=1` same-provider review MUST be rejected if any normalized path is protected).
- **Root cause**: `create_request()` calls `is_protected_change(raw_paths)` *before* `normalize_changed_paths(raw_paths)`, and `is_protected_change()` only executes `raw.strip().replace("\\", "/").lstrip("/")` without `posixpath.normpath` or `./` stripping. Consequently, `req["changed_paths"]` stores `"security/policy.py"` / `"auth/login.py"` while `req["protected"]` is stored as `False`.
- **Minimal counterexample**:
  ```python
  ledger.create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py"])
  ledger.record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)  # Succeeds!
  ledger.create_request("rev-2", SHA_B, "claude", changed_paths=["src/../auth/login.py"])
  ledger.record_review("rev-2", "claude", "Approved", tier=1, independent_session=True)  # Succeeds!
  ```

### 5. `resolve_unverified()` allows resolving superseded reviews and escalated commits (and poisons `check_push` in memory)
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L226-L241), [index.py](file:///tmp/repo/index.py#L51-L56)
- **Spec violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L44-L45) (§6: `resolve_unverified` MUST reject non-active/superseded `review_id` and commits currently in `EscalationRequired`).
- **Root cause**: `_apply_resolve_one()` never checks `cstate["active_request_id"] == rid` or `cstate["escalated"]`. Worse, it unconditionally calls `self.index.on_record_updated(rec["commit_sha"], rec)`, which inserts a newly approved *superseded* record into `_approved_cache`, bypassing `check_push()` immediately in memory.
- **Minimal counterexample**:
  ```python
  # (a) Superseded review bypasses check_push in memory:
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1"])
  ledger.create_request("rev-2", SHA_A, "claude")
  ledger.record_review("rev-2", "codex", "NeedsRevision")
  ledger.resolve_unverified("rev-1", "U1", "stale ev")  # Succeeds; sets rev-1 Approved
  ledger.check_push(SHA_A)  # (True, "Push allowed by rev-1") while active rev-2 is NeedsRevision!

  # (b) Escalated commit mutation:
  ledger.create_request("rev-3", SHA_B, "claude")
  ledger.record_review("rev-3", "codex", "Approved", required_unverified=["U1"])
  ledger.escalate("rev-3", "dispute")
  ledger.resolve_unverified("rev-3", "U1", "ev while escalated")  # Succeeds; clears U1 before accept_current
  ```

### 6. `PendingUnverified` resets `revision_rounds` and clears `reopen_pending`, breaking the Single Reopen Rule
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L143-L152)
- **Spec violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L29) (§3: recording `PendingUnverified` MUST NOT clear the reopen restriction or reset `revision_rounds` back to `0` so as to grant two fresh rejection rounds if later superseded and rejected).
- **Root cause**: The `else:` branch at [ledger.py](file:///tmp/repo/ledger.py#L150-L152) executes for *both* `"Approved"` and `"PendingUnverified"`, setting `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`.
- **Minimal counterexample**:
  ```python
  ledger.create_request("rev-1", SHA_A, "claude"); ledger.record_review("rev-1", "codex", "NeedsRevision")
  ledger.create_request("rev-2", SHA_A, "claude"); ledger.record_review("rev-2", "codex", "NeedsRevision")
  ledger.resolve_escalation(SHA_A, "reopen_once", "one retry")
  ledger.create_request("rev-3", SHA_A, "claude")
  ledger.record_review("rev-3", "codex", "PendingUnverified", required_unverified=["U1"])  # Clears reopen_pending & revision_rounds!
  ledger.create_request("rev-4", SHA_A, "claude")
  rec = ledger.record_review("rev-4", "codex", "NeedsRevision")  # Returns "NeedsRevision" instead of "EscalationRequired"
  ledger.create_request("rev-5", SHA_A, "claude")                # Succeeds (extra rejection round granted)
  ```

### 7. Ambiguous short-SHA prefixes silently match the first commit instead of raising `LedgerError`
- **Evidence**: [index.py](file:///tmp/repo/index.py#L37-L45) (invoked by `check_merge` [ledger.py](file:///tmp/repo/ledger.py#L381), `check_push` [ledger.py](file:///tmp/repo/ledger.py#L396), `resolve_escalation` [ledger.py](file:///tmp/repo/ledger.py#L278), and `amend` [ledger.py](file:///tmp/repo/ledger.py#L322))
- **Spec violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L49) (§6: if a prefix matches more than one known commit, MUST raise `LedgerError`).
- **Root cause**: `resolve_commit_sha()` immediately returns on the first `sha.startswith(ref)` hit without scanning for additional matches.
- **Minimal counterexample**:
  ```python
  SHA_1 = "abcdef1000000000000000000000000000000001"
  SHA_2 = "abcdef1000000000000000000000000000000002"
  ledger.create_request("rev-1", SHA_1, "claude"); ledger.record_review("rev-1", "codex", "Approved")
  ledger.create_request("rev-2", SHA_2, "claude"); ledger.record_review("rev-2", "codex", "NeedsRevision")
  ledger.check_merge("abcdef1")  # (True, "Merge allowed by rev-1"); must raise LedgerError
  ledger.check_push("abcdef1")   # (True, "Push allowed by rev-1"); must raise LedgerError
  ```

### 8. Boolean values (`True`/`False`) are accepted as `tier`
- **Evidence**: [policy.py](file:///tmp/repo/policy.py#L9-L13)
- **Spec violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L10) (§2: `tier` MUST be an exact integer in `{0, 1, 2}`; booleans `True`/`False` MUST be rejected with `LedgerError`).
- **Root cause**: `isinstance(tier, int)` is `True` for `bool` in Python (`True == 1`, `False == 0`), so `validate_tier()` accepts `tier=True` as `1` and `tier=False` as `0`.
- **Minimal counterexample**:
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "claude", "Approved", tier=True, independent_session=True)  # Stored as tier=1
  ledger.create_request("rev-2", SHA_B, "claude")
  ledger.record_review("rev-2", "claude", "Approved", tier=False)                           # Stored as tier=0, self_audit=True
  ```

### 9. Bare `str` in `required_unverified` is split into single characters (and `""` silently becomes `[]`)
- **Evidence**: [models.py](file:///tmp/repo/models.py#L50-L63)
- **Spec violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L43) (§6: `required_unverified` MUST be a list/tuple of non-empty strings; passing a bare `str` MUST raise `LedgerError`, not split characters).
- **Root cause**: Unlike `normalize_changed_paths()` directly above it, `normalize_unverified()` lacks a `isinstance(items, (list, tuple))` check. Iterating a bare `str` splits it character-by-character, and `""` yields `[]`.
- **Minimal counterexample**:
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  rec1 = ledger.record_review("rev-1", "codex", "Approved", required_unverified="U1")  # required_unverified == ["U", "1"]
  ledger.create_request("rev-2", SHA_B, "claude")
  rec2 = ledger.record_review("rev-2", "codex", "Approved", required_unverified="")    # status == "Approved", required_unverified == []
  ```

---

## Majors

### 1. `escalate()` accepts superseded `review_id`s and `amend()` ignores `old_cstate["escalated"]`, permitting escalation bypass
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L254-L275), [ledger.py](file:///tmp/repo/ledger.py#L287-L294), [ledger.py](file:///tmp/repo/ledger.py#L327-L331)
- **Impact**: Calling `escalate("rev-1", "reason")` on a superseded `rev-1` when `rev-2` is active and `Approved` sets `cstate["escalated"] = True` and mutates historical `rev-1["status"]` to `"EscalationRequired"`, leaving active `rev-2["status"]` as `"Approved"`. Thereafter:
  1. `amend(SHA_A, SHA_B, "carry", verified_cmd_ok=True)` succeeds on the escalated commit `SHA_A` because `amend()` never checks `old_cstate["escalated"]`.
  2. `resolve_escalation(SHA_A, "reopen_once", "retry")` clears `escalated` while `rev-2` remains `"Approved"`, immediately re-enabling `check_merge(SHA_A)` without requiring a new review round.

### 2. Invalid input types raise raw `AttributeError`/`TypeError` instead of `LedgerError(ValueError)`
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L55-L57) + [policy.py](file:///tmp/repo/policy.py#L21), [models.py](file:///tmp/repo/models.py#L56), [ledger.py](file:///tmp/repo/ledger.py#L100)
- **Spec violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L6) (§1: every invariant violation MUST raise `LedgerError(ValueError)`).
- **Counterexamples**:
  - `create_request("r1", SHA_A, "claude", changed_paths=[123])` raises `AttributeError` (because `is_protected_change` runs before `normalize_changed_paths`).
  - `create_request("r2", SHA_A, "claude", changed_paths=123)` raises `TypeError`.
  - `record_review("r3", "codex", [])` raises `TypeError: unhashable type: 'list'`.
  - `record_review("r3", "codex", "Approved", required_unverified=123)` raises `TypeError` (and non-list/tuple containers like `dict`/`set` are silently accepted).

### 3. Baseline test suite in [test_ledger.py](file:///tmp/repo/test_ledger.py) systematically omits reload, nested rollback, and adversarial coverage
- **Evidence**: [test_ledger.py](file:///tmp/repo/test_ledger.py#L32-L36), [test_ledger.py](file:///tmp/repo/test_ledger.py#L49-L52), [test_ledger.py](file:///tmp/repo/test_ledger.py#L78-L84), [test_ledger.py](file:///tmp/repo/test_ledger.py#L134-L141), [test_ledger.py](file:///tmp/repo/test_ledger.py#L161-L175)
- **Impact**: Every Blocker above passes all 20 tests because `test_needs_revision_blocks_both_gates_in_memory` and `test_amend_carries_approval_and_blocks_chain_in_memory` never reload from disk; `test_batch_happy_path_and_new_record_rollback` never includes `op="resolve"`; and there are no tests for ambiguous prefixes, `./`/`..` protected paths, `bool` tiers, bare-string `required_unverified`, `resolve_unverified` on superseded/escalated reviews, or `reopen_once` followed by `PendingUnverified`.

---

## Minors

1. **`amend()` does not supersede an existing `Pending` request on `new_commit_sha`**: [ledger.py](file:///tmp/repo/ledger.py#L367-L371) replaces `new_cstate["active_request_id"]` without setting a prior `Pending` request's `status` to `"Superseded"` (inconsistent with `create_request()` at [ledger.py](file:///tmp/repo/ledger.py#L67-L69)).
2. **`normalize_sha()` lacks a 40-char upper bound and `create_request()`/`amend()` accept short SHAs as canonical commit keys**: [models.py](file:///tmp/repo/models.py#L24-L30) allows >40-char hex strings and stores short prefixes as commit keys, where the exact-match short-circuit in [index.py](file:///tmp/repo/index.py#L40-L41) can mask prefix collisions with full 40-char SHAs.
3. **`JsonStore.save()` leaks raw `OSError` on `mkdir`/`mkstemp`**: [storage.py](file:///tmp/repo/storage.py#L63-L65) runs outside the `try ... except OSError` wrapper ([storage.py](file:///tmp/repo/storage.py#L66-L75)), failing to convert directory/temp-file creation errors into `LedgerError`.
4. **`resolve_unverified()` allows mutating `required_unverified` on a `NeedsRevision` record**: [ledger.py](file:///tmp/repo/ledger.py#L226-L241) prevents status promotion unless `status == "PendingUnverified"`, but still pops items and records resolutions on an active `NeedsRevision` record that had `required_unverified` attached.

---

## Required-Unverified

- **Clearing `revision_rounds`/`reopen_pending` when `PendingUnverified` later resolves to `Approved`**: [SPEC.md](file:///tmp/repo/SPEC.md#L29) specifies that recording `PendingUnverified` must not reset `revision_rounds` or clear `reopen_pending`, but does not explicitly state whether subsequently clearing the last unverified item via `resolve_unverified()` (transitioning to `Approved` at [ledger.py](file:///tmp/repo/ledger.py#L237-L239)) should reset those counters; currently `_apply_resolve_one()` leaves them unchanged.
- **Fan-out amends from one approved commit to multiple target commits**: [SPEC.md](file:///tmp/repo/SPEC.md#L37) forbids chained amends (`amend_depth <= 1`), but does not explicitly clarify whether amending the same `old_commit_sha` to two distinct targets (`SHA_A -> SHA_B` and `SHA_A -> SHA_C`, currently allowed by [ledger.py](file:///tmp/repo/ledger.py#L315-L374)) is permitted or forbidden.
- **Directory-only protected path inputs and parent-escaping relative paths**: `posixpath.normpath("security/")` strips the trailing slash to `"security"` ([models.py](file:///tmp/repo/models.py#L38)), which does not match `PROTECTED_PREFIXES = ("security/", "auth/", "infra/")`, and `"../security/a.py"` normalizes to `"../security/a.py"`; [SPEC.md](file:///tmp/repo/SPEC.md#L14) does not specify whether parent-escaping or bare-directory paths should be rejected or treated as protected.
- **Crash-durability of parent directory entry after `os.replace`**: [storage.py](file:///tmp/repo/storage.py#L70-L71) calls `os.fsync` on the temp file before `os.replace`, without fsyncing the parent directory; actual power-loss durability was not tested.

---

## Notes

- All 20 baseline tests in [test_ledger.py](file:///tmp/repo/test_ledger.py) pass as-is, and every Blocker/Major counterexample above was empirically reproduced against the unmodified codebase using isolated temporary files.
- Per [SPEC.md](file:///tmp/repo/SPEC.md#L53-L57) (§7 Explicit Non-Goals), cross-process/distributed file locking, SQLite/Postgres backends, cryptographic ledger signing, tamper-proof audit logs, and multi-user RBAC/OAuth are explicitly out of scope for v1 and intentionally excluded from findings.

Verdict: NEEDS_REVISION

