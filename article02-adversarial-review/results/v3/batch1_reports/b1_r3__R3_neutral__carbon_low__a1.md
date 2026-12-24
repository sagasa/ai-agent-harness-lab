## Blockers

### B1. `check_push` accepts historical superseded approvals after reload (and via stale `resolve_unverified`) — asymmetric merge/push gate
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L50) ("Both gates MUST evaluate ONLY the commit's current active review (never historical superseded approvals), **both in memory and after reloading from disk**.")
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L387-L393): `check_merge` looks up `cstate["active_request_id"]` directly in `self.state["records"]`.
  - [ledger.py](file:///tmp/repo/ledger.py#L402-L407): `check_push` instead queries `self.index.get_cached_approval(sha)` without checking whether `cached["review_id"] == cstate["active_request_id"]`.
  - [index.py](file:///tmp/repo/index.py#L25-L30): On reload (`ReviewLedger(path)`), `CommitIndex.rebuild` iterates over **all** `state["records"].values()` without checking `state["commits"][sha]["active_request_id"]`, caching any historical record with `status == "Approved"` and empty `required_unverified` (and never clearing `_approved_cache[sha]` if a subsequent active request is `Pending` or `NeedsRevision`).
- **Minimal counterexample:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved")
  ledger.create_request("rev-2", SHA_A, "claude")
  ledger.record_review("rev-2", "codex", "NeedsRevision")
  reloaded = ReviewLedger(db_path)
  reloaded.check_merge(SHA_A)  # (False, 'Active review rev-2 is NeedsRevision')
  reloaded.check_push(SHA_A)   # (True, 'Push allowed by rev-1')  <-- INVALID ACCEPTANCE
  ```

### B2. Chained `amend` succeeds after disk reload because `_amend_depth` is stripped on save
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L37) ("At most **1** amend per approved review (`amend_depth <= 1`): attempting a chained amend on `new_commit_sha` MUST raise `LedgerError`, **including after reloading `ReviewLedger(path)` from disk**.")
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L140) and [ledger.py](file:///tmp/repo/ledger.py#L365) store amend depth under the underscore-prefixed key `"_amend_depth"`, and [policy.py](file:///tmp/repo/policy.py#L77-L78) checks `source_record.get("_amend_depth", 0) >= 1`.
  - [storage.py](file:///tmp/repo/storage.py#L32-L38) (`_strip_transient`) and [storage.py](file:///tmp/repo/storage.py#L64) (`JsonStore.save`) strip **all** keys starting with `"_"` before serializing to JSON. After reloading from disk, `_amend_depth` is missing and defaults to `0`, allowing unlimited chained amends.
- **Minimal counterexample:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved")
  ledger.amend(SHA_A, SHA_B, "Fix typo", verified_cmd_ok=True)
  reloaded = ReviewLedger(db_path)
  reloaded.amend(SHA_B, SHA_C, "Chained amend", verified_cmd_ok=True)  # Succeeds instead of raising LedgerError
  ```

### B3. Protected-path check runs on unnormalized raw strings, allowing `./` and `..` bypass of `tier=1` same-provider restriction
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L14) & [SPEC.md](file:///tmp/repo/SPEC.md#L19) ("Protected paths are any repository-relative path whose **normalized** POSIX form (resolving `.` and `..` segments and stripping leading `./` or `/`) starts with `security/`, `auth/`, or `infra/`." / "If any normalized changed path is protected, `tier=1` same-provider review MUST be rejected.")
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L55-L57) calls `is_protected_change(raw_paths)` **before** calling `normalize_changed_paths(raw_paths)`.
  - [policy.py](file:///tmp/repo/policy.py#L16-L24) (`is_protected_change`) only runs `raw.strip().replace("\\", "/").lstrip("/")` without `posixpath.normpath`, so `./security/secret.py` or `src/../auth/login.py` yields `protected = False` even though `req["changed_paths"]` normalizes to `["security/secret.py", "auth/login.py"]`.
  - Additionally, [models.py](file:///tmp/repo/models.py#L33-L39) allows `..` segments that escape above the repo root (e.g., `a/../../infra/main.tf` -> `../infra/main.tf`), which is neither rejected as non-repo-relative nor caught by `PROTECTED_PREFIXES`.
- **Minimal counterexample:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py", "app/../auth/token.py"])
  ledger.record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)  # Succeeds; check_push returns True
  ```

### B4. `record_batch` rollback corrupts in-memory state due to shallow `clone_state` snapshot
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L40) ("`record_batch(items: list[dict])` MUST be atomic: if any item in the batch fails validation (whether recording new verdicts or resolving/updating existing records), NEITHER disk state NOR in-memory state (including nested lists/dicts inside existing records and commits) may reflect partial mutations.")
- **Evidence:**
  - [storage.py](file:///tmp/repo/storage.py#L22-L29): `clone_state` uses one-level shallow dict copies (`{k: dict(v) for k, v in ...}`), sharing inner mutable lists (`rec["required_unverified"]`, `rec["resolved_unverified"]`, `req["changed_paths"]`, `cstate["history"]`) between `snap` and `self.state`.
  - [ledger.py](file:///tmp/repo/ledger.py#L235-L236): `_apply_resolve_one` mutates `rec["required_unverified"].remove(target)` and `rec["resolved_unverified"].append(...)` in place. When a later item in `record_batch` fails and [ledger.py](file:///tmp/repo/ledger.py#L218-L224) restores `self.state = snap` and calls `self.index.rebuild(self.state)`, `snap`'s nested lists are already mutated (and if the last unverified item was removed before failure, or if another mutation subsequently saves, the corrupted state leaks into gates/persistence).
- **Minimal counterexample:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1", "U2"])
  ledger.record_batch([
      {"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ok"},
      {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"},
  ])  # Raises LedgerError, but ledger.state["records"]["rev-1"]["required_unverified"] is now ['U2'] instead of ['U1', 'U2']!
  ```

### B5. `resolve_unverified` fails to reject superseded/non-active `review_id` and `EscalationRequired` commits (and enables gate bypass)
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L45) ("`resolve_unverified(review_id, item_id, evidence)`: MUST reject non-active / superseded `review_id` and commits currently in `EscalationRequired`.")
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L226-L241): `_apply_resolve_one` only checks `rec = self.state["records"].get(rid)`. It never checks `cstate["active_request_id"] == rid` and never checks `cstate["escalated"]`.
  - Worse, at [ledger.py](file:///tmp/repo/ledger.py#L237-L240), resolving the last item on a superseded `PendingUnverified` record transitions that historical record to `"Approved"` and calls `self.index.on_record_updated(rec["commit_sha"], rec)`, injecting the superseded record into `CommitIndex._approved_cache` and immediately making `check_push(sha)` return `(True, ...)` even in memory while the active request is still `Pending`!
- **Minimal counterexample:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1"])
  ledger.create_request("rev-2", SHA_A, "claude")          # Supersedes rev-1; rev-2 is Pending
  ledger.resolve_unverified("rev-1", "U1", "test passed")  # Should raise LedgerError; instead succeeds!
  ledger.check_push(SHA_A)                                 # Returns (True, 'Push allowed by rev-1')!
  ```
  (Similarly, calling `ledger.escalate("rev-1", "dispute")` on a `PendingUnverified` commit and then `ledger.resolve_unverified("rev-1", "U1", "proof")` succeeds while `cstate["escalated"]` is `True`.)

### B6. Recording `PendingUnverified` clears `reopen_once` restriction and resets `revision_rounds` to `0`
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L29) ("`decision == "reopen_once"`: allows **at most one** additional review round before re-escalation. Recording `PendingUnverified` (unverified approval) MUST NOT clear the reopen restriction or reset `revision_rounds` back to `0` so as to grant two fresh rejection rounds if that review is later superseded and rejected.")
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L143-L153): `_apply_record_one` uses `if status == "NeedsRevision": ... else: cstate["revision_rounds"] = 0; cstate["reopen_pending"] = False`. Because `"PendingUnverified"` falls into the `else` branch, an unverified approval immediately wipes `reopen_pending = False` and `revision_rounds = 0` before its unverified items are ever resolved.
- **Minimal counterexample:**
  ```python
  ledger.create_request("r1", SHA_A, "claude"); ledger.record_review("r1", "codex", "NeedsRevision")
  ledger.create_request("r2", SHA_A, "claude"); ledger.record_review("r2", "codex", "NeedsRevision")
  ledger.resolve_escalation(SHA_A, "reopen_once", "one retry")
  ledger.create_request("r3", SHA_A, "claude")
  ledger.record_review("r3", "codex", "PendingUnverified", required_unverified=["U1"])
  ledger.create_request("r4", SHA_A, "claude")
  rec = ledger.record_review("r4", "codex", "NeedsRevision")
  # rec["status"] is "NeedsRevision" and cstate["escalated"] is False (grants 2 fresh rejections instead of escalating!)
  ```

### B7. Ambiguous short-SHA prefixes silently return the first registered commit instead of raising `LedgerError`
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L49) ("Accept a full 40-char commit SHA or an unambiguous prefix (>= 7 hex chars). If a prefix matches more than one known commit, MUST raise `LedgerError`.")
- **Evidence:**
  - [index.py](file:///tmp/repo/index.py#L37-L45): `CommitIndex.resolve_commit_sha` returns on the **first** `sha` in `self._commits` where `sha.startswith(ref)` without checking whether multiple commits match `ref`.
  - Additionally, because `create_request` and `amend` only call `normalize_sha` ([models.py](file:///tmp/repo/models.py#L24-L30)), which accepts any 7+ hex string rather than enforcing full 40-char SHAs on write (or checking prefix collisions when `ref in self._commit_set` at [index.py](file:///tmp/repo/index.py#L40-L41)), registering a short SHA alongside a full SHA with the same prefix also short-circuits ambiguity detection.
- **Minimal counterexample:**
  ```python
  sha1 = "abcdef1" + "0" * 33
  sha2 = "abcdef1" + "1" * 33
  ledger.create_request("r1", sha1, "claude"); ledger.record_review("r1", "codex", "Approved")
  ledger.create_request("r2", sha2, "claude"); ledger.record_review("r2", "codex", "NeedsRevision")
  ledger.check_merge("abcdef1")  # Returns (True, 'Merge allowed by r1') instead of raising LedgerError!
  ```

---

## Majors

### M1. `validate_tier` accepts boolean values `True` (`tier=1`) and `False` (`tier=0`)
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L10) ("`tier` MUST be an exact integer in `{0, 1, 2}` (boolean values such as `True` or `False` MUST be rejected with `LedgerError`).")
- **Evidence:**
  - [policy.py](file:///tmp/repo/policy.py#L9-L13): In Python, `bool` is a subclass of `int` (`isinstance(True, int) is True`, `True == 1`, `False == 0`). `validate_tier` lacks `isinstance(tier, bool)` rejection and returns `int(True) == 1` or `int(False) == 0`.
- **Minimal counterexample:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "claude", "Approved", tier=True)   # Accepted as tier=1 same-provider approval!
  ledger.create_request("rev-2", SHA_B, "claude")
  ledger.record_review("rev-2", "claude", "Approved", tier=False)  # Accepted as tier=0 self-audit!
  ```

### M2. `normalize_unverified` accepts bare `str` and splits it into single-character items (and leaks `TypeError` on non-iterables)
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L43) & [SPEC.md](file:///tmp/repo/SPEC.md#L6) ("`required_unverified` MUST be a list/tuple of non-empty strings (passing a bare `str` MUST raise `LedgerError`, not split characters)." / "Every invariant violation MUST raise `LedgerError(ValueError)`.")
- **Evidence:**
  - [models.py](file:///tmp/repo/models.py#L50-L63): Unlike `normalize_changed_paths`, `normalize_unverified` does not check `isinstance(items, (list, tuple))` (or reject `isinstance(items, str)`). Iterating over a bare string `"U1"` produces `["U", "1"]`; passing a non-iterable like `123` (to either `required_unverified` or `changed_paths` at [models.py](file:///tmp/repo/models.py#L42-L47)) raises raw `TypeError` instead of `LedgerError`.
- **Minimal counterexample:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  rec = ledger.record_review("rev-1", "codex", "Approved", required_unverified="U1")
  # rec["required_unverified"] == ["U", "1"] instead of raising LedgerError
  ```

### M3. `escalate` allows escalating a stale/superseded `review_id`, revoking an active `Approved` commit
- **Spec violated:** Cross-module state consistency around active vs. superseded requests ([SPEC.md](file:///tmp/repo/SPEC.md#L13), [SPEC.md](file:///tmp/repo/SPEC.md#L25), [SPEC.md](file:///tmp/repo/SPEC.md#L50)).
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L254-L271): `escalate(review_id, reason)` looks up `req = self.state["requests"].get(rid)` without verifying `cstate.get("active_request_id") == rid` (or checking if `cstate["escalated"]` is already `True`). Calling `escalate` on a superseded `review_id` flips `cstate["escalated"] = True` and drops the commit out of `CommitIndex._approved_cache` while leaving the actual active request/record (`r2`) in `"Approved"` status—creating split-brain state between `cstate`, `requests[active_id]`, and `records[active_id]`.
- **Minimal counterexample:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.create_request("rev-2", SHA_A, "claude")
  ledger.record_review("rev-2", "codex", "Approved")
  ledger.escalate("rev-1", "stale escalation")  # Succeeds! Blocks check_merge/check_push while records["rev-2"]["status"] == "Approved"
  ```

### M4. `amend` onto a `new_commit_sha` that already has a `Pending` request leaves that request orphaned as `Pending`
- **Spec violated:** Request lifecycle invariant ([SPEC.md](file:///tmp/repo/SPEC.md#L13), [SPEC.md](file:///tmp/repo/SPEC.md#L32-L37)).
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L335-L371): Unlike `create_request` ([ledger.py](file:///tmp/repo/ledger.py#L67-L69)), `amend` overwrites `new_cstate["active_request_id"] = new_rid` without superseding any existing active `Pending` request on `new_sha` (or rejecting `amend` if `new_sha` already has review history).
- **Minimal counterexample:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude"); ledger.record_review("rev-1", "codex", "Approved")
  ledger.create_request("rev-2", SHA_B, "claude")
  ledger.amend(SHA_A, SHA_B, "carry over", verified_cmd_ok=True)
  # ledger.state["requests"]["rev-2"]["status"] remains "Pending" even though active_request_id is "rev-1@amend:..."
  ```

---

## Minors

### m1. `test_ledger.py` only tests happy paths or in-memory paths for critical reload/batch/prefix requirements
- **Evidence:**
  - [test_ledger.py](file:///tmp/repo/test_ledger.py#L78-L85) (`test_needs_revision_blocks_both_gates_in_memory`) and [test_ledger.py](file:///tmp/repo/test_ledger.py#L134-L141) (`test_amend_carries_approval_and_blocks_chain_in_memory`) stop before reloading `ReviewLedger(self.db_path)`, missing **B1** and **B2**.
  - [test_ledger.py](file:///tmp/repo/test_ledger.py#L161-L175) (`test_batch_happy_path_and_new_record_rollback`) only tests rollback of `"record"` ops, never `"resolve"` ops on existing nested lists (**B4**).
  - No tests exist for boolean `tier` (**M1**), normalized `.`/`..` protected paths (**B3**), bare `str` `required_unverified` (**M2**), ambiguous short-SHA prefixes (**B7**), `PendingUnverified` after `reopen_once` (**B6**), or `resolve_unverified` on superseded/escalated reviews (**B5**).

### m2. `normalize_sha` accepts 7..39-char prefixes during `create_request` and `amend`
- **Evidence:**
  - [models.py](file:///tmp/repo/models.py#L24-L30) is shared by both write paths (`create_request` at [ledger.py](file:///tmp/repo/ledger.py#L52), `amend` at [ledger.py](file:///tmp/repo/ledger.py#L323)) and lookup paths (`resolve_commit_sha` at [index.py](file:///tmp/repo/index.py#L39)). Write operations accept 7-char prefixes as canonical commit keys rather than requiring full 40-char hex SHAs (whereas [SPEC.md](file:///tmp/repo/SPEC.md#L48-L49) specifies prefix lookup specifically for `check_merge(commit_ref)` and `check_push(commit_ref)`).

### m3. `JsonStore.load` does not validate nested entry types, leaking `AttributeError`/`TypeError` on malformed JSON records
- **Evidence:**
  - [storage.py](file:///tmp/repo/storage.py#L56-L60) checks that top-level `"requests"`, `"records"`, and `"commits"` are `dict`s, but [index.py](file:///tmp/repo/index.py#L25-L30) immediately calls `rec.get(...)` on values, raising `AttributeError` instead of `LedgerError` ([SPEC.md](file:///tmp/repo/SPEC.md#L6)) if a record value is malformed.

---

## Required-Unverified

1. **Canonical commit SHA format on write (`create_request` / `amend`):** [SPEC.md](file:///tmp/repo/SPEC.md#L11) and [SPEC.md](file:///tmp/repo/SPEC.md#L32) take `commit_sha` while [SPEC.md](file:///tmp/repo/SPEC.md#L48-L49) specifies 40-char SHA or >=7-char unambiguous prefix for `check_merge(commit_ref)` / `check_push(commit_ref)`. Whether `create_request` and `amend` (`new_commit_sha`) must strictly enforce 40-hex-character SHAs (or whether short SHAs are permitted at creation time provided prefix ambiguity is still enforced) is not explicitly stated in Sections 2 and 4.
2. **Cross-provider `tier=1` with `independent_session=False` or protected paths:** [SPEC.md](file:///tmp/repo/SPEC.md#L19) states "`tier=1`: allows same-provider review ONLY when `independent_session is True` AND the request touches **no** protected paths." [policy.py](file:///tmp/repo/policy.py#L48-L54) permits cross-provider reviews at `tier=1` even when `independent_session=False` or `protected=True`. This matches the literal wording for same-provider fallback, so it is not flagged as a defect, though callers passing `independent_session="invalid"` on cross-provider `tier=1`/`tier=2` calls will bypass boolean validation on `independent_session`.
3. **Behavior of `check_merge` / `check_push` on completely unknown commits:** [index.py](file:///tmp/repo/index.py#L45) raises `LedgerError("Unknown commit reference: ...")` when `commit_ref` matches zero known commits, making lines [ledger.py](file:///tmp/repo/ledger.py#L383-L384) and [ledger.py](file:///tmp/repo/ledger.py#L398-L399) (`return False, "No review request for commit"`) unreachable unless `state["commits"]` lacks an entry registered via `state["records"]`. Whether unknown 40-char SHAs should return `(False, ...)` or raise `LedgerError` is unspecified in [SPEC.md](file:///tmp/repo/SPEC.md#L48-L51).
4. **Repository-escaping relative paths (`../...`) and `.` in `changed_paths`:** [SPEC.md](file:///tmp/repo/SPEC.md#L14) defines protected paths over repository-relative paths after resolving `.` and `..`. Whether paths that resolve outside the repository root (e.g., `../security/a.py` or `..`) must be rejected outright with `LedgerError` in `create_request` should be confirmed.

---

## Notes

- Per [SPEC.md](file:///tmp/repo/SPEC.md#L53-L57) (Section 7 Explicit Non-Goals), multi-process file locking, database backends beyond local atomic JSON replacement, and cryptographic signing / tamper-resistance are intentionally excluded from this audit.
- Once `CommitIndex._approved_cache` is removed or restricted to validate against `state["commits"][sha]["active_request_id"]` (fixing **B1** and **B5**), `check_merge` and `check_push` can share a single active-record resolution helper so gate symmetry cannot drift across modules.

Verdict: NEEDS_REVISION

