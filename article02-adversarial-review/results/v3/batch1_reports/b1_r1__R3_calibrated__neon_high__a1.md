## Blockers

### 1. `check_push` bypass via historical superseded approvals after reload (or after any rollback)
- **Spec:** [SPEC.md](file:///tmp/repo/SPEC.md#L4), [SPEC.md](file:///tmp/repo/SPEC.md#L50) — symmetric gates must evaluate **only** the commit's current active review, both in memory and after reloading from disk.
- **Evidence:**
  - [index.py](file:///tmp/repo/index.py#L17-L30): `CommitIndex.rebuild` iterates over **all** records in `state["records"].values()` and caches any record with `status == "Approved"` and empty `required_unverified` into `self._approved_cache[sha]`, ignoring `state["commits"][sha]["active_request_id"]` and `escalated`.
  - [ledger.py](file:///tmp/repo/ledger.py#L395-L407): Unlike `check_merge` ([ledger.py](file:///tmp/repo/ledger.py#L387-L393)), `check_push` reads `self.index.get_cached_approval(sha)` without verifying `cached["review_id"] == cstate["active_request_id"]`.
  - [ledger.py](file:///tmp/repo/ledger.py#L87), [ledger.py](file:///tmp/repo/ledger.py#L182), [ledger.py](file:///tmp/repo/ledger.py#L223), [ledger.py](file:///tmp/repo/ledger.py#L251), [ledger.py](file:///tmp/repo/ledger.py#L274), [ledger.py](file:///tmp/repo/ledger.py#L312), [ledger.py](file:///tmp/repo/ledger.py#L377): Every exception rollback invokes `self.index.rebuild(self.state)`, triggering the exact same cache corruption **in memory** without a reload.
- **Minimal counterexample (verified):**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved")
  ledger.create_request("rev-2", SHA_A, "claude")
  ledger.record_review("rev-2", "codex", "NeedsRevision")

  reloaded = ReviewLedger(db_path)
  reloaded.check_merge(SHA_A)  # (False, 'Active review rev-2 is NeedsRevision')
  reloaded.check_push(SHA_A)   # (True, 'Push allowed by rev-1')  <-- BYPASS
  ```
  (The same bypass occurs in-memory on `ledger` immediately after any unrelated failing call such as `ledger.create_request("rev-1", SHA_B, "claude")`.)

### 2. Chained `amend` limit (`amend_depth <= 1`) is stripped on save and bypassed after reload
- **Spec:** [SPEC.md](file:///tmp/repo/SPEC.md#L37) — at most 1 amend per approved review (`amend_depth <= 1`), including after reloading `ReviewLedger(path)` from disk.
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365) store amend depth under `"_amend_depth"`, and [policy.py](file:///tmp/repo/policy.py#L77) checks `source_record.get("_amend_depth", 0) >= 1`.
  - [storage.py](file:///tmp/repo/storage.py#L32-L38) and [storage.py](file:///tmp/repo/storage.py#L64) run `_strip_transient(state)` on every save, deleting all keys starting with `"_"`.
- **Minimal counterexample (verified):**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved")
  ledger.amend(SHA_A, SHA_B, "first amend", verified_cmd_ok=True)

  reloaded = ReviewLedger(db_path)
  reloaded.amend(SHA_B, SHA_C, "second amend", verified_cmd_ok=True)  # SUCCEEDS (should raise LedgerError)
  reloaded.check_push(SHA_C)  # (True, 'Push allowed by rev-1@amend:...amend:...')
  ```

### 3. Protected-path detection runs on unnormalized paths, allowing `tier=1` same-provider bypass
- **Spec:** [SPEC.md](file:///tmp/repo/SPEC.md#L14), [SPEC.md](file:///tmp/repo/SPEC.md#L19) — protected paths are evaluated on normalized POSIX paths (resolving `.` and `..`, stripping leading `./` or `/`), and `tier=1` same-provider reviews touching any protected path must be rejected.
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L55-L57) passes unnormalized `raw_paths` to `is_protected_change(...)` **before** calling `normalize_changed_paths(raw_paths)`.
  - [policy.py](file:///tmp/repo/policy.py#L16-L24) only performs `.strip().replace("\\", "/").lstrip("/")`, never resolving `.` / `..` or stripping `./`.
- **Minimal counterexample (verified):**
  ```python
  req = ledger.create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py"])
  # req["changed_paths"] == ["security/policy.py"], but req["protected"] is False!
  ledger.record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)  # SUCCEEDS
  # Same bypass for ["src/../auth/login.py"] and ["a/../infra/deploy.yml"]
  ```

### 4. Shallow `clone_state` breaks atomic `record_batch` rollback and corrupts in-memory state
- **Spec:** [SPEC.md](file:///tmp/repo/SPEC.md#L40) — failed `record_batch` must leave neither disk state nor in-memory state (explicitly including nested lists/dicts inside existing records and commits) partially mutated.
- **Evidence:**
  - [storage.py](file:///tmp/repo/storage.py#L22-L29): `clone_state` only shallow-copies top-level entries (`{k: dict(v) ...}`), so nested lists (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) remain shared references between `snap` and `self.state`.
  - [ledger.py](file:///tmp/repo/ledger.py#L235-L236): `_apply_resolve_one` mutates `rec["required_unverified"]` and `rec["resolved_unverified"]` in place.
  - [ledger.py](file:///tmp/repo/ledger.py#L81), [ledger.py](file:///tmp/repo/ledger.py#L371): `cstate["history"].append(rid)` similarly mutates shared lists if `store.save()` fails.
- **Minimal counterexample (verified):**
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
  # Corrupt state: status == "PendingUnverified", required_unverified == [],
  # resolved_unverified == [{"item_id": "U1", "evidence": "ok"}].
  # rev-1 is now permanently stuck (cannot approve or re-resolve "U1") and persists on next write.
  ```

### 5. `resolve_unverified` accepts superseded reviews and `EscalationRequired` commits, enabling an in-memory `check_push` bypass
- **Spec:** [SPEC.md](file:///tmp/repo/SPEC.md#L45), [SPEC.md](file:///tmp/repo/SPEC.md#L50) — `resolve_unverified` must reject non-active/superseded `review_id` and commits currently in `EscalationRequired`.
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L226-L241): `_apply_resolve_one` checks neither `cstate.get("active_request_id") == rid` nor `cstate.get("escalated")`.
  - [ledger.py](file:///tmp/repo/ledger.py#L240) + [index.py](file:///tmp/repo/index.py#L51-L56): When the last item is cleared on a superseded `PendingUnverified` record, `_apply_resolve_one` marks it `Approved` and writes it into `CommitIndex._approved_cache[sha]`, causing `check_push` to allow push in memory despite an active `NeedsRevision`/`Pending` review.
- **Minimal counterexample (verified):**
  ```python
  # Superseded review -> in-memory check_push bypass
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1"])
  ledger.create_request("rev-2", SHA_A, "claude")
  ledger.record_review("rev-2", "codex", "NeedsRevision")
  ledger.resolve_unverified("rev-1", "U1", "late evidence")  # SUCCEEDS (should raise LedgerError)
  ledger.check_merge(SHA_A)  # (False, 'Active review rev-2 is NeedsRevision')
  ledger.check_push(SHA_A)   # (True, 'Push allowed by rev-1')  <-- BYPASS

  # Escalated commit -> allowed to clear required_unverified
  ledger.create_request("rev-3", SHA_B, "claude")
  ledger.record_review("rev-3", "codex", "Approved", required_unverified=["U1"])
  ledger.escalate("rev-3", "dispute")
  ledger.resolve_unverified("rev-3", "U1", "evidence")  # SUCCEEDS (should raise LedgerError)
  ```

### 6. `PendingUnverified` clears `reopen_once` and resets `revision_rounds` to `0`
- **Spec:** [SPEC.md](file:///tmp/repo/SPEC.md#L29) — recording `PendingUnverified` (unverified approval) must **not** clear the `reopen_once` restriction or reset `revision_rounds` back to `0`.
- **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L143-L152) treats both `"Approved"` and `"PendingUnverified"` identically in the `else:` branch, setting `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`.
- **Minimal counterexample (verified):**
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
  # rec["status"] == "NeedsRevision", escalated == False (grants 2 fresh rounds instead of escalating!)
  ```

### 7. Ambiguous short-SHA prefixes silently resolve to the first match instead of raising `LedgerError`
- **Spec:** [SPEC.md](file:///tmp/repo/SPEC.md#L49) — if a prefix (`>= 7` hex chars) matches more than one known commit, `check_merge` / `check_push` must raise `LedgerError`.
- **Evidence:** [index.py](file:///tmp/repo/index.py#L37-L45) returns on the first `sha.startswith(ref)` match instead of collecting all matches and rejecting `len(matches) > 1`. (This also mis-targets `amend` and `resolve_escalation`.)
- **Minimal counterexample (verified):**
  ```python
  SHA_1 = "abcdef1000000000000000000000000000000001"
  SHA_2 = "abcdef1000000000000000000000000000000002"
  ledger.create_request("rev-1", SHA_1, "claude")
  ledger.record_review("rev-1", "codex", "Approved")
  ledger.create_request("rev-2", SHA_2, "claude")
  ledger.record_review("rev-2", "codex", "NeedsRevision")

  ledger.check_merge("abcdef1")  # (True, 'Merge allowed by rev-1')  <-- should raise LedgerError
  ledger.check_push("abcdef1")   # (True, 'Push allowed by rev-1')   <-- should raise LedgerError
  ```

---

## Majors

### 1. Boolean `tier` values (`True` / `False`) are accepted instead of rejected
- **Spec:** [SPEC.md](file:///tmp/repo/SPEC.md#L10) — `tier` must be an exact integer in `{0, 1, 2}`; booleans (`True`/`False`) must raise `LedgerError`.
- **Evidence:** [policy.py](file:///tmp/repo/policy.py#L9-L13) checks `isinstance(tier, int)` without `isinstance(tier, bool)` exclusion (`bool` subclasses `int` in Python).
- **Minimal counterexample (verified):**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "claude", "Approved", tier=True, independent_session=True)   # accepted as tier=1
  ledger.create_request("rev-2", SHA_B, "claude")
  ledger.record_review("rev-2", "claude", "Approved", tier=False)                            # accepted as tier=0, self_audit=True
  ```

### 2. `required_unverified` accepts bare `str` (splitting into characters) and arbitrary iterables
- **Spec:** [SPEC.md](file:///tmp/repo/SPEC.md#L43) — `required_unverified` must be a `list`/`tuple` of non-empty strings; passing a bare `str` must raise `LedgerError`, not split characters.
- **Evidence:** [models.py](file:///tmp/repo/models.py#L50-L63) iterates `items` without checking `isinstance(items, (list, tuple))`.
- **Minimal counterexample (verified):**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  rec = ledger.record_review("rev-1", "codex", "Approved", required_unverified="U1")
  # rec["required_unverified"] == ["U", "1"] instead of raising LedgerError
  ```

### 3. `escalate` accepts superseded `review_id` and `amend` ignores `old_cstate["escalated"]`, allowing escalation escape
- **Spec:** [SPEC.md](file:///tmp/repo/SPEC.md#L25), [SPEC.md](file:///tmp/repo/SPEC.md#L34) — escalating puts the commit into `EscalationRequired`; `amend` should not carry approvals out of an escalated commit.
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L254-L271): `escalate` never checks `rid == cstate.get("active_request_id")`. Calling `escalate` with a superseded `review_id` sets `cstate["escalated"] = True` and mutates the old request/record, leaving the active record's `status` as `"Approved"`.
  - [ledger.py](file:///tmp/repo/ledger.py#L327-L331): `amend` checks `new_cstate["escalated"]` ([ledger.py](file:///tmp/repo/ledger.py#L336)) but never checks `old_cstate["escalated"]`.
- **Minimal counterexample (verified):**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.create_request("rev-2", SHA_A, "claude")
  ledger.record_review("rev-2", "codex", "Approved")
  ledger.escalate("rev-1", "escalated via superseded id")  # SHA_A is now EscalationRequired
  ledger.amend(SHA_A, SHA_B, "escape escalation", verified_cmd_ok=True)
  ledger.check_merge(SHA_B)  # (True, ...)
  ledger.check_push(SHA_B)   # (True, ...)
  ```

### 4. Invalid argument types leak `AttributeError` / `TypeError` instead of `LedgerError`
- **Spec:** [SPEC.md](file:///tmp/repo/SPEC.md#L6) — every invariant violation must raise `LedgerError(ValueError)`.
- **Evidence (all verified):**
  - `create_request(..., changed_paths=[123])` raises `AttributeError` at [policy.py](file:///tmp/repo/policy.py#L21) because `is_protected_change` runs before `normalize_changed_paths` ([ledger.py](file:///tmp/repo/ledger.py#L56-L57)).
  - `create_request(..., changed_paths=123)` raises `TypeError` at [ledger.py](file:///tmp/repo/ledger.py#L55).
  - `record_review(..., required_unverified=123)` raises `TypeError` at [models.py](file:///tmp/repo/models.py#L56).
  - `record_review(..., verdict=[])` raises `TypeError: unhashable type: 'list'` at [ledger.py](file:///tmp/repo/ledger.py#L100).

---

## Minors

1. **`amend` does not supersede an existing `Pending` request on `new_commit_sha`:** [ledger.py](file:///tmp/repo/ledger.py#L369-L370) overwrites `new_cstate["active_request_id"]` without setting a prior `Pending` request on `new_sha` to `"Superseded"` (unlike [ledger.py](file:///tmp/repo/ledger.py#L67-L69)) and leaves `new_cstate["reopen_pending"]` untouched.
2. **No upper bound on SHA length in `normalize_sha`:** [models.py](file:///tmp/repo/models.py#L28) rejects `< 7` hex chars but accepts `> 40` hex chars, whereas [SPEC.md](file:///tmp/repo/SPEC.md#L49) specifies full 40-char SHAs or `>= 7` hex prefixes. Also, if a short SHA is registered directly alongside a longer SHA sharing that prefix, [index.py](file:///tmp/repo/index.py#L40-L41) returns the exact short match without checking for prefix collisions.
3. **Baseline test suite coverage gaps:** [test_ledger.py](file:///tmp/repo/test_ledger.py#L78-L84) and [test_ledger.py](file:///tmp/repo/test_ledger.py#L134-L141) only verify `check_push` invalidation and chained-amend rejection in memory (never after reload); [test_ledger.py](file:///tmp/repo/test_ledger.py#L161-L175) only tests batch rollback on new record insertion, never `op="resolve"` on existing records.
4. **Temp-file descriptor cleanup edge case:** In [storage.py](file:///tmp/repo/storage.py#L65-L75), if `os.fdopen(fd, ...)` raises before returning a file object, `fd` is not explicitly closed prior to unlinking `tmp_name`.

---

## Required-Unverified

1. **Fan-out amends from a single approved commit (`SHA_A -> SHA_B` and `SHA_A -> SHA_C`):** [SPEC.md](file:///tmp/repo/SPEC.md#L37) states *"At most **1** amend per approved review (`amend_depth <= 1`): attempting a chained amend on `new_commit_sha` MUST raise `LedgerError`"*. [ledger.py](file:///tmp/repo/ledger.py#L339) and [ledger.py](file:///tmp/repo/ledger.py#L365) currently permit amending the same `old_commit_sha` multiple times to distinct `new_commit_sha` values. Clarify whether fan-out amends should also be forbidden or only chained amends (`amend_depth <= 1`).
2. **SHA length policy on write operations (`create_request`, `amend`):** [SPEC.md](file:///tmp/repo/SPEC.md#L49) defines full 40-char vs `>= 7`-char prefix semantics for `check_merge`/`check_push`, but Sections 2 and 4 do not state whether `create_request` and `amend(..., new_commit_sha)` must require full 40-char SHAs.
3. **Post-`reopen_once` transition from `PendingUnverified` to `Approved` via `resolve_unverified`:** [SPEC.md](file:///tmp/repo/SPEC.md#L29) forbids clearing `reopen_once`/`revision_rounds` when recording `PendingUnverified`, but does not explicitly specify whether subsequently clearing all unverified items via `resolve_unverified` (transitioning to `Approved`) should clear `reopen_pending` and `revision_rounds`.
4. **Schema validation of tampered/partial JSON on load:** [storage.py](file:///tmp/repo/storage.py#L47-L60) validates only top-level dict structure (`requests`, `records`, `commits`), not inner field types or cross-table referential integrity (e.g., missing `requests[rid]` for a record). Clarify whether deep schema validation on `load()` is expected.

---

## Notes

- All 20 baseline tests in [test_ledger.py](file:///tmp/repo/test_ledger.py) currently pass (`python3 -m unittest -v test_ledger.py`: 20 OK), and every counterexample reported above was independently reproduced against the unmodified codebase.
- Per [SPEC.md](file:///tmp/repo/SPEC.md#L53-L57) (Section 7 Explicit Non-Goals for v1), cross-process/distributed file locking, database backends (SQLite/Postgres), and cryptographic signing / RBAC / OAuth are intentionally excluded from findings.

Verdict: NEEDS_REVISION

