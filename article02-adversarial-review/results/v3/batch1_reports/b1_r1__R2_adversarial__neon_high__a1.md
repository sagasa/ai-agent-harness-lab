# Adversarial Code Review: `review_ledger_v2`

Reviewed [SPEC.md](file:///tmp/repo/SPEC.md), [models.py](file:///tmp/repo/models.py), [storage.py](file:///tmp/repo/storage.py), [index.py](file:///tmp/repo/index.py), [policy.py](file:///tmp/repo/policy.py), [ledger.py](file:///tmp/repo/ledger.py), and [test_ledger.py](file:///tmp/repo/test_ledger.py). While all 20 baseline unit tests pass, adversarial testing exposes multiple critical gate bypasses, state corruption bugs, and direct specification violations.

---

## Blockers

### 1. Chained amend limit (`amend_depth <= 1`) is completely bypassed after reload — and `_`-prefixed `review_id` causes silent data loss & crashes
- **Evidence**:
  - [storage.py](file:///tmp/repo/storage.py#L32-L38) and [storage.py](file:///tmp/repo/storage.py#L64): `_strip_transient()` recursively drops **every** dict key starting with `"_"` before persisting JSON.
  - [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), and [policy.py](file:///tmp/repo/policy.py#L77): Amend depth is tracked solely via `"_amend_depth"` (never checked via `amended_from`), so saving to disk strips `_amend_depth` completely. On reload, `source_rec.get("_amend_depth", 0)` evaluates to `0`, permitting unlimited chained amends across reloads (violating [SPEC.md](file:///tmp/repo/SPEC.md#L37)).
  - Additionally, because `state["requests"]` and `state["records"]` are keyed by user-supplied `review_id`, any `review_id` beginning with `"_"` (e.g., `"_rev1"`) is silently deleted from both mappings on save while `state["commits"][sha]["active_request_id"]` still points to `"_rev1"`. Subsequent `create_request` on that commit crashes with `KeyError: '_rev1'` at [ledger.py](file:///tmp/repo/ledger.py#L68).
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude")
  l.record_review("r1", "codex", "Approved")
  l.amend(SHA_A, SHA_B, "amend 1", verified_cmd_ok=True)
  l2 = ReviewLedger(path)  # _amend_depth stripped on save
  l2.amend(SHA_B, SHA_C, "amend 2", verified_cmd_ok=True)  # SUCCEEDS (must raise LedgerError)

  # Underscore review_id data loss + crash:
  l3 = ReviewLedger(path2)
  l3.create_request("_rev1", SHA_A, "claude")
  l3.record_review("_rev1", "codex", "Approved")
  l4 = ReviewLedger(path2)
  l4.check_merge(SHA_A)  # (False, 'Active review request is Pending') - record lost!
  l4.create_request("rev2", SHA_A, "claude")  # Raises KeyError: '_rev1'
  ```

### 2. `check_push` gate is bypassed by superseded historical approvals after reload or any in-memory rollback
- **Evidence**:
  - [index.py](file:///tmp/repo/index.py#L17-L30): `CommitIndex.rebuild()` iterates over all historical records in `state["records"].values()` and sets `self._approved_cache[sha] = rec` for any record with `status == "Approved"` without verifying `rec["review_id"] == state["commits"][sha]["active_request_id"]`.
  - [ledger.py](file:///tmp/repo/ledger.py#L395-L407): Unlike `check_merge`, `check_push` evaluates `self.index.get_cached_approval(sha)` instead of the commit's `active_request_id`.
  - This breaks merge/push symmetry ([SPEC.md](file:///tmp/repo/SPEC.md#L50)) in two distinct ways whenever an `Approved` review (`r1`) is later superseded by a `Pending`, `NeedsRevision`, or `PendingUnverified` review (`r2`):
    1. After reloading `ReviewLedger(path)` from disk (`__init__` calls `index.rebuild`).
    2. **In memory without reloading** whenever *any* unrelated operation fails and hits its rollback handler (`self.index.rebuild(self.state)` at [ledger.py](file:///tmp/repo/ledger.py#L87), [L182](file:///tmp/repo/ledger.py#L182), [L223](file:///tmp/repo/ledger.py#L223), etc.).
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude")
  l.record_review("r1", "codex", "Approved")
  l.create_request("r2", SHA_A, "claude")
  l.record_review("r2", "codex", "NeedsRevision")
  # Trigger any failed op -> rollback rebuilds index from all historical records:
  try:
      l.create_request("r2", SHA_B, "claude")
  except LedgerError:
      pass
  l.check_merge(SHA_A)  # (False, 'Active review r2 is NeedsRevision')
  l.check_push(SHA_A)   # (True, 'Push allowed by r1')  <-- BYPASS in memory!

  l2 = ReviewLedger(path)
  l2.check_push(SHA_A)  # (True, 'Push allowed by r1')  <-- BYPASS after reload!
  ```

### 3. Protected-path policy bypassed via `.` / `..` / `./` path normalization order bug
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L55-L57): `create_request` evaluates `protected = is_protected_change(raw_paths)` **before** calling `normalize_changed_paths(raw_paths)`.
  - [policy.py](file:///tmp/repo/policy.py#L16-L24): `is_protected_change` only runs `raw.strip().replace("\\", "/").lstrip("/")` and never resolves `.` or `..` segments or strips leading `./`.
  - Violates [SPEC.md](file:///tmp/repo/SPEC.md#L14) and [SPEC.md](file:///tmp/repo/SPEC.md#L19): normalized protected paths are stored with `"protected": False`, allowing `tier=1` same-provider reviews on `security/`, `auth/`, and `infra/` changes.
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  req = l.create_request(
      "r1", SHA_A, "claude",
      changed_paths=["./security/policy.py", "src/../auth/login.py", "a/b/../../infra/main.tf"],
  )
  # req["changed_paths"] == ['security/policy.py', 'auth/login.py', 'infra/main.tf']
  # req["protected"] == False
  l.record_review("r1", "claude", "Approved", tier=1, independent_session=True)  # SUCCEEDS (must raise LedgerError)
  ```

### 4. Shallow `clone_state` breaks `record_batch` atomicity and corrupts in-memory state on rollback
- **Evidence**:
  - [storage.py](file:///tmp/repo/storage.py#L22-L29): `clone_state()` only copies one level (`dict(v)`). Nested mutable containers inside `records` (`required_unverified`, `resolved_unverified`), `commits` (`history`), and `requests` (`changed_paths`) are shared by reference between `self.state` and `snap`.
  - [ledger.py](file:///tmp/repo/ledger.py#L189) and [ledger.py](file:///tmp/repo/ledger.py#L235-L236): In `record_batch`, an `op="resolve"` mutates `rec["required_unverified"].remove(target)` and `rec["resolved_unverified"].append(...)` in place. When a subsequent batch item fails, restoring `self.state = snap` restores `rec["status"] = "PendingUnverified"` while keeping the mutated `required_unverified = []` and `resolved_unverified = [...]`!
  - The review is permanently wedged in memory (`status == "PendingUnverified"` with zero items left to resolve), and the next successful save writes this corrupted state to disk. Violates [SPEC.md](file:///tmp/repo/SPEC.md#L40). The same shallow-copy flaw leaks failed `cstate["history"].append(...)` mutations on `store.save()` failure in `create_request` ([ledger.py](file:///tmp/repo/ledger.py#L81)) and `amend` ([ledger.py](file:///tmp/repo/ledger.py#L371)).
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude")
  l.record_review("r1", "codex", "Approved", required_unverified=["U1"])
  try:
      l.record_batch([
          {"op": "resolve", "review_id": "r1", "item_id": "U1", "evidence": "ev"},
          {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"},
      ])
  except LedgerError:
      pass
  rec = l.state["records"]["r1"]
  # rec["status"] == "PendingUnverified", rec["required_unverified"] == [], rec["resolved_unverified"] == [{'item_id': 'U1', 'evidence': 'ev'}]
  ```

### 5. `resolve_unverified` accepts superseded reviews and escalated commits, allowing direct in-memory `check_push` bypass
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L226-L241): `_apply_resolve_one()` never checks that `rid == cstate["active_request_id"]` and never checks `cstate["escalated"]` (directly violating [SPEC.md](file:///tmp/repo/SPEC.md#L45)).
  - Worse, line [240](file:///tmp/repo/ledger.py#L240) unconditionally calls `self.index.on_record_updated(rec["commit_sha"], rec)`, which overwrites `_approved_cache[sha]` with the superseded record and immediately makes `check_push(sha)` return `True` even while the active review is `NeedsRevision` or `Pending`.
- **Reproduction**:
  ```python
  # (a) Superseded review resolution bypasses check_push in memory:
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude")
  l.record_review("r1", "codex", "Approved", required_unverified=["U1"])
  l.create_request("r2", SHA_A, "claude")
  l.record_review("r2", "codex", "NeedsRevision")
  l.resolve_unverified("r1", "U1", "stale evidence")  # SUCCEEDS (must raise LedgerError)
  l.check_merge(SHA_A)  # (False, 'Active review r2 is NeedsRevision')
  l.check_push(SHA_A)   # (True, 'Push allowed by r1')  <-- BYPASS!

  # (b) Resolution while EscalationRequired:
  l2 = ReviewLedger(path2)
  l2.create_request("r1", SHA_A, "claude")
  l2.record_review("r1", "codex", "Approved", required_unverified=["U1"])
  l2.escalate("r1", "dispute")
  l2.resolve_unverified("r1", "U1", "ev")  # SUCCEEDS (must raise LedgerError), clears required_unverified to []
  ```

### 6. Single-reopen rule (`reopen_once`) and escalation counter bypassed via `PendingUnverified`
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L143-L152): The `else:` branch resets `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False` for **both** `"Approved"` and `"PendingUnverified"`.
  - Directly violates [SPEC.md](file:///tmp/repo/SPEC.md#L29): recording `PendingUnverified` after `reopen_once` clears the reopen restriction and grants two fresh `NeedsRevision` rounds instead of re-escalating on the next rejection (and allows indefinitely resetting `revision_rounds` to avoid escalation altogether).
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude"); l.record_review("r1", "codex", "NeedsRevision")
  l.create_request("r2", SHA_A, "claude"); l.record_review("r2", "codex", "NeedsRevision")
  l.resolve_escalation(SHA_A, "reopen_once", "one retry")
  l.create_request("r3", SHA_A, "claude")
  l.record_review("r3", "codex", "Approved", required_unverified=["U1"])  # PendingUnverified resets rounds=0, reopen_pending=False!
  l.create_request("r4", SHA_A, "claude")
  rec4 = l.record_review("r4", "codex", "NeedsRevision")
  # rec4["status"] == "NeedsRevision", escalated == False, revision_rounds == 1 (must be EscalationRequired!)
  ```

### 7. Ambiguous short-SHA prefixes silently return the first matching commit instead of raising `LedgerError`
- **Evidence**:
  - [index.py](file:///tmp/repo/index.py#L37-L45): `resolve_commit_sha()` returns on the first `sha.startswith(ref)` match instead of collecting all matches and rejecting `len(matches) > 1`.
  - Violates [SPEC.md](file:///tmp/repo/SPEC.md#L49) across `check_merge`, `check_push`, `amend`, and `resolve_escalation`: querying an ambiguous prefix can silently approve a rejected commit by matching an earlier approved commit with the same prefix.
- **Reproduction**:
  ```python
  SHA_A1 = "a1b2c3d4e5f60000000000000000000000000001"
  SHA_A2 = "a1b2c3d4e5f60000000000000000000000000002"
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A1, "claude"); l.record_review("r1", "codex", "Approved")
  l.create_request("r2", SHA_A2, "claude"); l.record_review("r2", "codex", "NeedsRevision")
  l.check_merge("a1b2c3d")  # (True, 'Merge allowed by r1') -- must raise LedgerError!
  l.check_push("a1b2c3d")   # (True, 'Push allowed by r1')  -- must raise LedgerError!
  ```

---

## Majors

### 1. Boolean `tier` values (`True` / `False`) are accepted as integers `1` / `0`
- **Evidence**: [policy.py](file:///tmp/repo/policy.py#L9-L13) checks `isinstance(tier, int)` without rejecting `isinstance(tier, bool)`. Because `bool` subclasses `int` in Python, `tier=True` is accepted as `tier=1` and `tier=False` is accepted as `tier=0` (`self_audit=True`), directly violating [SPEC.md](file:///tmp/repo/SPEC.md#L10).
- **Reproduction**:
  ```python
  l.create_request("r1", SHA_A, "claude")
  l.record_review("r1", "claude", "Approved", tier=True, independent_session=True)   # returns tier=1
  l.create_request("r2", SHA_B, "claude")
  l.record_review("r2", "claude", "Approved", tier=False)  # returns tier=0, self_audit=True
  ```

### 2. Bare string `required_unverified` splits into individual characters instead of raising `LedgerError`
- **Evidence**: [models.py](file:///tmp/repo/models.py#L50-L63) iterates directly over `items` without checking `isinstance(items, (list, tuple))`. Directly violates [SPEC.md](file:///tmp/repo/SPEC.md#L43):
  - `required_unverified="U1"` produces `["U", "1"]`.
  - `required_unverified=""` silently returns `[]`.
  - `dict` and `set` values are accepted instead of rejected; non-iterables like `123` raise raw `TypeError` instead of `LedgerError`.
- **Reproduction**:
  ```python
  l.create_request("r1", SHA_A, "claude")
  rec = l.record_review("r1", "codex", "Approved", required_unverified="U1")
  # rec["required_unverified"] == ['U', '1'] (must raise LedgerError)
  ```

### 3. `escalate()` allows stale `review_id` and `amend()` skips checking `old_cstate["escalated"]`, enabling escalation escape
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L254-L275): `escalate()` does not verify `cstate.get("active_request_id") == rid`. Calling `escalate()` on an older superseded `review_id` marks the commit `escalated = True` while leaving the active `Approved` record's `status` untouched as `"Approved"`.
  - [ledger.py](file:///tmp/repo/ledger.py#L327-L331): `amend()` checks `check_amend_eligibility(source_rec, ...)` without checking `old_cstate["escalated"]`, so amending from the escalated commit succeeds and creates an unescalated `Approved` commit on `new_commit_sha`.
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude"); l.record_review("r1", "codex", "NeedsRevision")
  l.create_request("r2", SHA_A, "claude"); l.record_review("r2", "codex", "Approved")
  l.escalate("r1", "stale escalation")  # escalates SHA_A, leaves r2.status == "Approved"
  l.amend(SHA_A, SHA_B, "escape escalation", verified_cmd_ok=True)  # SUCCEEDS
  l.check_merge(SHA_B)  # (True, ...)
  ```

### 4. Invalid inputs and persistence errors leak raw Python exceptions instead of `LedgerError`
- **Evidence**: [SPEC.md](file:///tmp/repo/SPEC.md#L6) mandates that every invariant violation MUST raise `LedgerError(ValueError)`, yet multiple paths raise unhandled built-in exceptions:
  - [policy.py](file:///tmp/repo/policy.py#L21): `create_request(..., changed_paths=[123])` or `changed_paths=b"security/a.py"` raises `AttributeError` (`raw.strip()`) because `is_protected_change` runs before type validation in `normalize_changed_paths`.
  - [ledger.py](file:///tmp/repo/ledger.py#L55): `create_request(..., changed_paths=123)` raises `TypeError: 'int' object is not iterable`.
  - [ledger.py](file:///tmp/repo/ledger.py#L100): `record_review(..., verdict=["Approved"])` raises `TypeError: unhashable type: 'list'` on membership lookup in `frozenset` `VALID_VERDICTS`.
  - [models.py](file:///tmp/repo/models.py#L56): `record_review(..., required_unverified=123)` raises `TypeError: 'int' object is not iterable`.
  - [storage.py](file:///tmp/repo/storage.py#L63-L65): `self.path.parent.mkdir(...)` and `tempfile.mkstemp(...)` sit **outside** the `try ... except OSError:` block, leaking raw `PermissionError`/`OSError` when the target directory is unwritable instead of `LedgerError`.
- **Reproduction**:
  ```python
  l.create_request("x1", SHA_A, "claude", changed_paths=[123])    # AttributeError
  l.create_request("x2", SHA_A, "claude", changed_paths=123)      # TypeError
  l.record_review("r1", "codex", ["Approved"])                    # TypeError
  l.record_review("r1", "codex", "Approved", required_unverified=123)  # TypeError
  # In a chmod 0555 directory:
  ReviewLedger(ro_dir / "ledger.json").create_request("r1", SHA_A, "claude")  # PermissionError
  ```

---

## Minors

### 1. `normalize_sha` lacks a 40-char upper bound, and short SHAs are accepted as canonical commit keys
- **Evidence**: [models.py](file:///tmp/repo/models.py#L24-L30) only checks `len(cleaned) < 7`, accepting arbitrary lengths like 50 hex chars. Furthermore, `create_request` ([ledger.py](file:///tmp/repo/ledger.py#L52)) and `amend` ([ledger.py](file:///tmp/repo/ledger.py#L323-L325)) allow 7-char prefixes as new commit keys, permitting split-brain tracking of the same commit under both short and full SHAs — and even amending a commit onto its own 7-char prefix (`l.amend(SHA_A, SHA_A[:7], "self", verified_cmd_ok=True)` bypasses `old_sha == new_sha`).

### 2. Path normalization edge cases for trailing-slash protected directories and repo-escaping `..` paths
- **Evidence**: [models.py](file:///tmp/repo/models.py#L33-L39):
  - `posixpath.normpath("security/")` strips the trailing slash to `"security"`. Even after fixing `is_protected_change` to run on `norm_paths`, checking only `.startswith(("security/", "auth/", "infra/"))` will still miss `"security/"`, `"auth/"`, and `"infra/"`.
  - `normalize_path("../security/a.py")` returns `"../security/a.py"` rather than rejecting paths that escape the repository root.

### 3. `amend()` does not supersede an existing `Pending` request or reset `reopen_pending` on `new_commit_sha`, and permits unlimited fan-out amends
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L335-L372):
  - If `new_commit_sha` already has an active `Pending` request, `amend()` overwrites `active_request_id` without marking the prior request `"Superseded"`, and does not clear `new_cstate["reopen_pending"]`.
  - A single approved commit `SHA_A` can be amended repeatedly to arbitrarily many distinct commits (`SHA_A -> SHA_B`, `SHA_A -> SHA_C`, ...).

### 4. Coupling fix needed in `_apply_resolve_one` when `PendingUnverified` stops clearing `reopen_pending`/`revision_rounds`
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L237-L240): When transitioning an active `PendingUnverified` record to `Approved` on clearing the last unverified item, `_apply_resolve_one` does not reset `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`. Once Blocker #6 is fixed, failing to reset these upon final verification would leave `reopen_pending=True` even after full approval.

### 5. Loose boolean check on `allow_tier0` and unverified resolution allowed on non-`PendingUnverified` records
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L405): `check_push(SHA_A, allow_tier0="false")` evaluates truthy and allows pushing a `tier=0` self-audit. Using `allow_tier0 is True` (or rejecting non-bool) avoids footguns.
  - [ledger.py](file:///tmp/repo/ledger.py#L226-L241): `_apply_resolve_one` allows resolving `required_unverified` entries attached to a `NeedsRevision` record rather than restricting resolution to `PendingUnverified` active records.

### 6. Baseline test suite leaves all adversarial invariants untested
- **Evidence**: [test_ledger.py](file:///tmp/repo/test_ledger.py#L1-L186) only tests in-memory happy paths and never exercises post-reload amend chaining, post-reload/post-rollback `check_push` after supersede, `./`/`..` protected paths, `op="resolve"` inside failing `record_batch`, ambiguous SHA prefixes, `PendingUnverified` after `reopen_once`, `resolve_unverified` on superseded/escalated reviews, boolean tiers, or bare-string `required_unverified`.

---

Verdict: NEEDS_REVISION

