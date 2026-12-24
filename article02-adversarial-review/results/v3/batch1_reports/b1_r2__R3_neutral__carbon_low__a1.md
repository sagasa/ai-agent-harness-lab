Audit of [models.py](file:///tmp/repo/models.py), [storage.py](file:///tmp/repo/storage.py), [index.py](file:///tmp/repo/index.py), [policy.py](file:///tmp/repo/policy.py), [ledger.py](file:///tmp/repo/ledger.py), and [test_ledger.py](file:///tmp/repo/test_ledger.py) against [SPEC.md](file:///tmp/repo/SPEC.md).

---

## Blockers

### B1. `check_push` authorizes rejected/superseded commits after reload (`CommitIndex.rebuild` indexes historical records)
- **Spec:** Section 6 (`check_push` / `check_merge` MUST evaluate **only** the commit's current active review—never historical superseded approvals—**both in memory and after reloading from disk**).
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L402-L407): `check_push` delegates solely to `self.index.get_cached_approval(sha)` instead of resolving `cstate["active_request_id"]`.
  - [index.py](file:///tmp/repo/index.py#L25-L30): `CommitIndex.rebuild()` iterates over every record in `state["records"].values()` without checking whether `rec["review_id"] == state["commits"][sha]["active_request_id"]`. Any later non-approved review (`NeedsRevision`, `PendingUnverified`) or unrecorded `Pending` request leaves the historical `Approved` record in `_approved_cache`.
- **Minimal Counterexample:**
  ```python
  L = ReviewLedger(path)
  L.create_request("r1", SHA_A, "claude")
  L.record_review("r1", "codex", "Approved")
  L.create_request("r2", SHA_A, "claude")
  L.record_review("r2", "codex", "NeedsRevision")
  reloaded = ReviewLedger(path)
  reloaded.check_merge(SHA_A)  # (False, "Active review r2 is NeedsRevision")
  reloaded.check_push(SHA_A)   # (True, "Push allowed by r1")  <-- INVALID ACCEPTANCE
  ```

### B2. Chained `amend` succeeds after reload (`_amend_depth` is stripped on save)
- **Spec:** Section 4.4 (`amend_depth <= 1`: attempting a chained amend on `new_commit_sha` MUST raise `LedgerError`, **including after reloading `ReviewLedger(path)` from disk**).
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L140) and [ledger.py](file:///tmp/repo/ledger.py#L365): stores amend depth under underscore-prefixed key `"_amend_depth"`.
  - [storage.py](file:///tmp/repo/storage.py#L32-L38) and [storage.py](file:///tmp/repo/storage.py#L64): `_strip_transient()` strips all keys starting with `"_"` before writing JSON to disk.
  - [policy.py](file:///tmp/repo/policy.py#L77): `source_record.get("_amend_depth", 0) >= 1` defaults back to `0` after `ReviewLedger(path)` reloads from disk.
- **Minimal Counterexample:**
  ```python
  L = ReviewLedger(path)
  L.create_request("r1", SHA_A, "claude")
  L.record_review("r1", "codex", "Approved")
  L.amend(SHA_A, SHA_B, "typo", verified_cmd_ok=True)
  reloaded = ReviewLedger(path)
  reloaded.amend(SHA_B, SHA_C, "chained amend", verified_cmd_ok=True)  # Succeeds instead of raising LedgerError
  ```

### B3. Protected-path check runs on raw paths before POSIX normalization, bypassing `tier=1` restriction
- **Spec:** Section 2 (Protected paths are any repository-relative path whose **normalized** POSIX form—resolving `.` and `..` segments and stripping leading `./` or `/`—starts with `security/`, `auth/`, or `infra/`. If any normalized changed path is protected, `tier=1` same-provider review MUST be rejected).
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L55-L57): `create_request` calls `is_protected_change(raw_paths ...)` **before** `normalize_changed_paths(raw_paths)`.
  - [policy.py](file:///tmp/repo/policy.py#L16-L24): `is_protected_change` only calls `.strip().replace("\\", "/").lstrip("/")` without `posixpath.normpath`, missing `./security/...`, `src/../security/...`, `auth/../infra/...`, etc.
  - Additionally, [models.py](file:///tmp/repo/models.py#L33-L39) (`normalize_path`) allows `..` traversal segments (e.g., `"../security/key.pem"` normalizes to `"../security/key.pem"`, which neither raises `LedgerError` nor matches `PROTECTED_PREFIXES`).
- **Minimal Counterexample:**
  ```python
  L.create_request("r1", SHA_A, "claude", changed_paths=["./security/secrets.py"])
  # stored changed_paths is ["security/secrets.py"], yet stored protected is False!
  L.record_review("r1", "claude", "Approved", tier=1, independent_session=True)  # Succeeds; gates pass!
  ```

### B4. `resolve_unverified` accepts superseded `review_id`s and `EscalationRequired` commits—and poisons `_approved_cache` in memory
- **Spec:** Section 6 (`resolve_unverified` MUST reject non-active / superseded `review_id` and commits currently in `EscalationRequired`; `check_push` MUST evaluate ONLY the commit's current active review).
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L226-L241): `_apply_resolve_one` never checks `cstate["active_request_id"] == rid` or `cstate["escalated"]`.
  - Worse, line 240 unconditionally calls `self.index.on_record_updated(rec["commit_sha"], rec)`, inserting the **superseded** record into `CommitIndex._approved_cache[sha]` and immediately unlocking `check_push(sha)` in memory even when the active request is still `Pending` or `NeedsRevision`.
- **Minimal Counterexample:**
  ```python
  L.create_request("r1", SHA_A, "claude")
  L.record_review("r1", "codex", "Approved", required_unverified=["U1"])
  L.create_request("r2", SHA_A, "claude")          # r1 is now Superseded; r2 is Pending
  L.resolve_unverified("r1", "U1", "pytest pass")  # Succeeds on superseded r1 (violates Spec §6)
  L.check_push(SHA_A)                              # (True, "Push allowed by r1") while r2 is Pending!

  # Also succeeds during EscalationRequired:
  L.create_request("r3", SHA_B, "claude")
  L.record_review("r3", "codex", "Approved", required_unverified=["U1"])
  L.escalate("r3", "security hold")
  L.resolve_unverified("r3", "U1", "override attempt")  # Succeeds instead of raising LedgerError
  ```

### B5. `record_batch` rollback corrupts in-memory state due to shallow `clone_state`
- **Spec:** Section 5 (`record_batch` MUST be atomic: if any item in the batch fails validation, NEITHER disk state NOR in-memory state—**including nested lists/dicts inside existing records and commits**—may reflect partial mutations).
- **Evidence:**
  - [storage.py](file:///tmp/repo/storage.py#L22-L29): `clone_state` performs a 1-level shallow `dict(v)` copy of each request, record, and commit entry. Nested lists (`rec["required_unverified"]`, `rec["resolved_unverified"]`, `cstate["history"]`, `req["changed_paths"]`) remain aliased between `snap` and `self.state`.
  - [ledger.py](file:///tmp/repo/ledger.py#L235-L236): `_apply_resolve_one` mutates `rec["required_unverified"].remove(...)` and `rec["resolved_unverified"].append(...)` in place. When a later batch item fails and `self.state = snap` executes ([ledger.py](file:///tmp/repo/ledger.py#L218-L224)), the mutated lists remain in `self.state` (diverging from disk as well).
- **Minimal Counterexample:**
  ```python
  L.create_request("r1", SHA_A, "claude")
  L.record_review("r1", "codex", "Approved", required_unverified=["U1", "U2"])
  try:
      L.record_batch([
          {"op": "resolve", "review_id": "r1", "item_id": "U1", "evidence": "ok"},
          {"op": "resolve", "review_id": "r1", "item_id": "NONEXISTENT", "evidence": "ok"},
      ])
  except LedgerError:
      pass
  # In-memory state is permanently mutated even though batch failed:
  L.state["records"]["r1"]["required_unverified"]  # ['U2'] instead of ['U1', 'U2']
  L.state["records"]["r1"]["resolved_unverified"]  # [{'item_id': 'U1', 'evidence': 'ok'}] instead of []
  ```

### B6. Boolean `tier` values (`True` / `False`) are accepted instead of raising `LedgerError`
- **Spec:** Section 2 (`tier` MUST be an exact integer in `{0, 1, 2}`; boolean values such as `True` or `False` MUST be rejected with `LedgerError`).
- **Evidence:**
  - [policy.py](file:///tmp/repo/policy.py#L9-L13): `validate_tier` checks `isinstance(tier, int)` without `isinstance(tier, bool)`. In Python, `bool` is a subclass of `int` (`isinstance(False, int) is True` and `False in (0, 1, 2)` is `True`), silently coercing `False -> 0` (self-audit!) and `True -> 1`.
- **Minimal Counterexample:**
  ```python
  L.create_request("r1", SHA_A, "claude")
  rec = L.record_review("r1", "claude", "Approved", tier=False)
  # Succeeds with rec["tier"] == 0, rec["self_audit"] == True instead of raising LedgerError!
  ```

### B7. `reopen_once` restriction and `revision_rounds` are wiped by recording `PendingUnverified`
- **Spec:** Section 3 (`decision == "reopen_once"` allows **at most one** additional review round before re-escalation. Recording `PendingUnverified`—unverified approval—MUST NOT clear the reopen restriction or reset `revision_rounds` back to `0` so as to grant two fresh rejection rounds if that review is later superseded and rejected).
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L143-L153): `_apply_record_one` takes the `else:` branch for every status other than `"NeedsRevision"` (including `"PendingUnverified"`), resetting `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`.
- **Minimal Counterexample:**
  ```python
  L.create_request("r1", SHA_A, "claude"); L.record_review("r1", "codex", "NeedsRevision")
  L.create_request("r2", SHA_A, "claude"); L.record_review("r2", "codex", "NeedsRevision")
  L.resolve_escalation(SHA_A, "reopen_once", "one last shot")
  L.create_request("r3", SHA_A, "claude")
  L.record_review("r3", "codex", "Approved", required_unverified=["U1"])  # status == PendingUnverified
  L.create_request("r4", SHA_A, "claude")
  rec = L.record_review("r4", "codex", "NeedsRevision")
  # rec["status"] is "NeedsRevision" and commit is NOT escalated (grants 2 fresh rounds)!
  ```

---

## Majors

### M1. Ambiguous short-SHA prefix returns first registered commit instead of raising `LedgerError`
- **Spec:** Section 6 (`check_merge` and `check_push` accept a full 40-char commit SHA or an unambiguous prefix `>= 7` hex chars. If a prefix matches more than one known commit, MUST raise `LedgerError`).
- **Evidence:**
  - [index.py](file:///tmp/repo/index.py#L37-L45): `resolve_commit_sha` returns on the **first** match in `for sha in self._commits: if sha.startswith(ref): return sha` without checking whether multiple commits match `ref`. Furthermore, if a short SHA (`< 40` chars, see M3) is itself in `_commit_set`, line 40 (`if ref in self._commit_set: return ref`) short-circuits even when longer SHAs also share that prefix.
- **Minimal Counterexample:**
  ```python
  L.create_request("r1", "abcdef1" + "0" * 33, "claude")
  L.record_review("r1", "codex", "Approved")
  L.create_request("r2", "abcdef1" + "1" * 33, "claude")
  L.check_merge("abcdef1")  # Returns (True, "Merge allowed by r1") instead of raising LedgerError!
  ```

### M2. `required_unverified` accepts a bare `str` (splitting characters) and non-list/tuple iterables, or leaks `TypeError`
- **Spec:** Section 6 (`required_unverified` MUST be a list/tuple of non-empty strings; passing a bare `str` MUST raise `LedgerError`, not split characters) and Section 1 (every invariant violation MUST raise `LedgerError`).
- **Evidence:**
  - [models.py](file:///tmp/repo/models.py#L50-L63): `normalize_unverified` checks only `if items is None: return []` and immediately iterates `for raw in items:`. It does not enforce `isinstance(items, (list, tuple))`. Passing `"U1"` splits it into `['U', '1']`; passing `{"U1": 1}` extracts dict keys; passing `123` raises `TypeError` instead of `LedgerError`.
- **Minimal Counterexample:**
  ```python
  L.create_request("r1", SHA_A, "claude")
  rec = L.record_review("r1", "codex", "Approved", required_unverified="U1")
  # rec["required_unverified"] == ["U", "1"] instead of raising LedgerError!
  ```

### M3. `create_request` and `amend` accept non-40-char commit SHAs (7..39 or >40 hex chars)
- **Spec:** Section 6 distinguishes stored full 40-char commit SHAs from `>= 7`-char lookup prefixes (`Accept a full 40-char commit SHA or an unambiguous prefix (>= 7 hex chars)`).
- **Evidence:**
  - [models.py](file:///tmp/repo/models.py#L24-L30): `normalize_sha` validates `len(cleaned) >= 7` with **no upper bound and no 40-char check**, and is reused identically for write operations (`create_request` at [ledger.py](file:///tmp/repo/ledger.py#L52), `amend` `new_commit_sha` at [ledger.py](file:///tmp/repo/ledger.py#L323)) as well as read lookups (`resolve_commit_sha` at [index.py](file:///tmp/repo/index.py#L39)).
- **Minimal Counterexample:**
  ```python
  L.create_request("r1", "abcdef1", "claude")      # Stores 7-char prefix as full commit_sha
  L.create_request("r2", "a" * 64, "claude")       # Stores 64-char string as commit_sha
  ```

### M4. Non-`LedgerError` exceptions (`AttributeError`, `TypeError`) leak on malformed `changed_paths`
- **Spec:** Section 1 (Every invariant violation MUST raise `LedgerError(ValueError)`).
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L55-L57): `list(changed_paths)` raises `TypeError` when `changed_paths=123`; `is_protected_change` ([policy.py](file:///tmp/repo/policy.py#L21)) calls `raw.strip()` before `normalize_changed_paths` validates element types, raising `AttributeError` when `changed_paths=[None]` or `[123]`.
- **Minimal Counterexample:**
  ```python
  L.create_request("r1", SHA_A, "claude", changed_paths=[None])  # Raises AttributeError, not LedgerError
  ```

### M5. `escalate` allows a stale/superseded `review_id` to overwrite commit escalation state
- **Spec:** Sections 2 & 3 (Superseded reviews are inactive; escalation tracks the commit's active review lifecycle).
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L254-L271): `escalate(review_id, reason)` looks up `req = self.state["requests"].get(rid)` without verifying `cstate.get("active_request_id") == rid`. Calling `escalate` on an old superseded `review_id` puts an already-`Approved` commit into `EscalationRequired` while leaving the active record's `rec["status"] == "Approved"`.
- **Minimal Counterexample:**
  ```python
  L.create_request("r1", SHA_A, "claude")
  L.create_request("r2", SHA_A, "claude")  # r1 is now Superseded
  L.record_review("r2", "codex", "Approved")
  L.escalate("r1", "stale escalate")       # Escalates SHA_A via superseded r1!
  ```

---

## Minors

### m1. `amend` onto a target commit with an existing `Pending` request leaves that request `"Pending"` instead of `"Superseded"`
- **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L335-L371) overwrites `new_cstate["active_request_id"] = new_rid` without marking any prior `Pending` request on `new_sha` as `"Superseded"` (unlike `create_request` at lines 67–69).
- **Counterexample:** `L.create_request("r_old", SHA_B, "claude")` followed by `L.amend(SHA_A, SHA_B, "fix", True)` leaves `L.state["requests"]["r_old"]["status"] == "Pending"`.

### m2. Unreachable dead branch in `check_merge` / `check_push` for unrecorded commits
- **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L381-L384) and [ledger.py](file:///tmp/repo/ledger.py#L396-L399) check `if not cstate or not cstate.get("active_request_id"): return False, "No review request for commit"`, but `self.index.resolve_commit_sha(commit_ref)` immediately above always raises `LedgerError("Unknown commit reference")` for any commit SHA not already registered in `CommitIndex`.

### m3. `test_ledger.py` masks every cross-module and reload failure
- **Evidence:** [test_ledger.py](file:///tmp/repo/test_ledger.py) explicitly names tests `test_needs_revision_blocks_both_gates_in_memory` (line 78) and `test_amend_carries_approval_and_blocks_chain_in_memory` (line 134) without testing reload behavior on either path, omits ambiguous short-SHA collision tests, omits `tier=True`/`False` tests, omits `./security/...` / `../` path tests, and omits `record_batch` rollback tests on `op="resolve"`.

---

## Required-Unverified

1. **Behavior of `check_merge` / `check_push` on a valid 40-char SHA with zero requests:** [SPEC.md](file:///tmp/repo/SPEC.md#L48-L51) does not explicitly state whether querying an unknown 40-char commit SHA should return `(False, "No review request for commit")` (as [ledger.py](file:///tmp/repo/ledger.py#L383-L384) appears to have intended) or raise `LedgerError` (as [index.py](file:///tmp/repo/index.py#L45) currently forces).
2. **`tier=1` cross-provider `independent_session=False` semantics:** [SPEC.md](file:///tmp/repo/SPEC.md#L19) specifies same-provider constraints for `tier=1`, while leaving unspecified whether `tier=1` with *different* providers and `independent_session=False` should be permitted (as [policy.py](file:///tmp/repo/policy.py#L48-L54) currently allows).
3. **`amend` interaction with pre-existing commits/reviews on `new_commit_sha`:** [SPEC.md](file:///tmp/repo/SPEC.md#L32-L37) does not specify whether `new_commit_sha` must be a brand-new unseen commit SHA or whether amending onto a commit that already has prior `NeedsRevision` history (`reopened_once=True`) is permitted.
4. **Repository-escaping paths (`../...`) in `changed_paths`:** [SPEC.md](file:///tmp/repo/SPEC.md#L14) defines protected paths over repository-relative paths resolving `.` and `..`, but does not explicitly state whether paths resolving above the repository root (e.g., `"../outside.py"` or `"."`) must raise `LedgerError`.

---

## Notes

- Per [SPEC.md](file:///tmp/repo/SPEC.md#L53-L57) Section 7 (Explicit Non-Goals), single-file local JSON persistence without cross-process file locking (`fcntl`/`flock`), lack of database backends, and lack of cryptographic tamper-proofing/RBAC are intentional v1 design choices and are excluded from findings above.
- On POSIX filesystems, durability after `os.replace(tmp_name, self.path)` ([storage.py](file:///tmp/repo/storage.py#L71)) can optionally `os.fsync` the parent directory descriptor if power-loss crash durability is desired in future versions.

Verdict: NEEDS_REVISION

