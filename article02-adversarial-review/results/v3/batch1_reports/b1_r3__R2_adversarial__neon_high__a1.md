## Blockers

### 1. Historical superseded approvals are resurrected by `CommitIndex.rebuild()`, bypassing `check_push`
- **Evidence**: [index.py](file:///tmp/repo/index.py#L17-L30), [ledger.py](file:///tmp/repo/ledger.py#L395-L407), and every rollback handler calling `self.index.rebuild(self.state)` ([ledger.py](file:///tmp/repo/ledger.py#L87), [L182](file:///tmp/repo/ledger.py#L182), [L219](file:///tmp/repo/ledger.py#L219), [L223](file:///tmp/repo/ledger.py#L223), [L251](file:///tmp/repo/ledger.py#L251), [L274](file:///tmp/repo/ledger.py#L274), [L312](file:///tmp/repo/ledger.py#L312), [L377](file:///tmp/repo/ledger.py#L377)).
- **Spec Violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L50) requires both gates to evaluate **only** the commit's current active review, both in memory and after reloading from disk.
- **Root Cause**: `check_push` consults `self.index.get_cached_approval(sha)` instead of looking up `cstate["active_request_id"]` in `self.state["records"]`. Meanwhile, `CommitIndex.rebuild()` iterates over **all** historical records in `state["records"].values()` and inserts any `status == "Approved"` record into `_approved_cache[sha]` without checking whether it is the commit's `active_request_id`. Thus, reloading from disk — **or** triggering any failed operation in memory (which calls `self.index.rebuild(self.state)`) — resurrects a superseded approval even when the active request is `Pending`, `NeedsRevision`, or `PendingUnverified`.
- **Reproduction**:
  ```python
  ledger.create_request("r1", SHA_A, "claude")
  ledger.record_review("r1", "codex", "Approved")
  ledger.create_request("r2", SHA_A, "claude")
  ledger.record_review("r2", "codex", "NeedsRevision")

  # Exploit A (in-memory, no reload): trigger any rollback
  try:
      ledger.create_request("r1", SHA_A, "claude")  # duplicate -> raises & rebuilds index
  except LedgerError:
      pass
  assert ledger.check_merge(SHA_A)[0] is False
  assert ledger.check_push(SHA_A)[0] is True  # BYPASS: "Push allowed by r1"

  # Exploit B (after reload):
  reloaded = ReviewLedger(db_path)
  assert reloaded.check_merge(SHA_A)[0] is False
  assert reloaded.check_push(SHA_A)[0] is True  # BYPASS: "Push allowed by r1"
  ```

### 2. Chained amend limit (`amend_depth <= 1`) is stripped on persistence and bypassed after reload
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77-L78), and [storage.py](file:///tmp/repo/storage.py#L32-L38), [L64](file:///tmp/repo/storage.py#L64).
- **Spec Violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L37) requires at most 1 amend per approved review (`amend_depth <= 1`), including after reloading `ReviewLedger(path)` from disk.
- **Root Cause**: `amend()` stores the counter under the underscore-prefixed key `"_amend_depth"`, and `check_amend_eligibility()` checks `source_record.get("_amend_depth", 0) >= 1`. However, `JsonStore.save()` passes state through `_strip_transient()`, which drops every dict key starting with `"_"`. After reload, `"_amend_depth"` is absent, defaulting to `0` and allowing unlimited chained amends (`A -> B -> reload -> C -> reload -> D...`). (Note that `"amended_from"` is persisted, yet `check_amend_eligibility()` ignores it.)
- **Reproduction**:
  ```python
  ledger.create_request("r1", SHA_A, "claude")
  ledger.record_review("r1", "codex", "Approved")
  ledger.amend(SHA_A, SHA_B, "first amend", verified_cmd_ok=True)
  reloaded = ReviewLedger(db_path)
  # Succeeds instead of raising LedgerError:
  rec = reloaded.amend(SHA_B, SHA_C, "chained amend", verified_cmd_ok=True)
  assert reloaded.check_push(SHA_C)[0] is True
  ```

### 3. Protected-path enforcement bypassed via unnormalized paths (`./`, `..`, `/./`)
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L55-L57) and [policy.py](file:///tmp/repo/policy.py#L16-L24).
- **Spec Violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L14) & [L19](file:///tmp/repo/SPEC.md#L19) require checking protected prefixes (`security/`, `auth/`, `infra/`) against the **normalized** POSIX path (resolving `.` and `..` and stripping leading `./` or `/`), rejecting `tier=1` same-provider reviews when any normalized changed path is protected.
- **Root Cause**: `create_request()` calls `is_protected_change(raw_paths)` **before** `normalize_changed_paths(raw_paths)`. `is_protected_change()` only calls `.strip().replace("\\", "/").lstrip("/")` and never resolves `.` or `..` segments or strips `./`. Consequently, requests touching `./security/policy.py`, `src/../auth/login.py`, `/./infra/main.tf`, or `app\\..\\security\\x.py` are stored with normalized `changed_paths` (`["security/policy.py"]`) alongside `"protected": False`, allowing `tier=1` same-provider approval.
- **Reproduction**:
  ```python
  for idx, (sha, path) in enumerate([
      (SHA_A, "./security/policy.py"),
      (SHA_B, "src/../auth/login.py"),
      (SHA_C, "foo/../infra/main.tf"),
  ]):
      req = ledger.create_request(f"r{idx}", sha, "claude", changed_paths=[path])
      assert req["protected"] is False  # BUG: stored path is normalized, protected is False
      # Succeeds instead of raising LedgerError:
      ledger.record_review(f"r{idx}", "claude", "Approved", tier=1, independent_session=True)
  ```

### 4. Shallow `clone_state()` breaks `record_batch` atomicity and permanently corrupts in-memory state
- **Evidence**: [storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L189-L224), [L235-L236](file:///tmp/repo/ledger.py#L235-L236), [L81](file:///tmp/repo/ledger.py#L81), [L371](file:///tmp/repo/ledger.py#L371).
- **Spec Violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L40) requires `record_batch` failures to leave neither disk nor in-memory state (explicitly including nested lists/dicts inside existing records and commits) partially mutated.
- **Root Cause**: `clone_state()` only performs shallow `dict(v)` copies of each request, record, and commit dict, sharing nested mutable lists (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) between `snap` and `self.state`. When an earlier operation in `record_batch` mutates `rec["required_unverified"].remove(target)` and `rec["resolved_unverified"].append(...)` and a subsequent operation fails, restoring `self.state = snap` leaves those nested lists mutated. Worse, if the batch resolved the **last** unverified item before failing, `rec["status"]` rolls back to `"PendingUnverified"` while `rec["required_unverified"]` stays `[]` — permanently bricking the review in memory (and persisting the corruption on the next unrelated `save()`). The same shallow-copy flaw leaks `rid` into `commit["history"]` if `store.save()` fails in `create_request()` or `amend()`.
- **Reproduction**:
  ```python
  ledger.create_request("r1", SHA_A, "claude")
  ledger.record_review("r1", "codex", "Approved", required_unverified=["U1"])
  try:
      ledger.record_batch([
          {"op": "resolve", "review_id": "r1", "item_id": "U1", "evidence": "ok"},
          {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"},
      ])
  except LedgerError:
      pass
  rec = ledger.state["records"]["r1"]
  assert rec["status"] == "PendingUnverified"
  assert rec["required_unverified"] == []  # CORRUPTED! "U1" vanished; review can never be resolved
  assert len(rec["resolved_unverified"]) == 1  # CORRUPTED!
  ```

### 5. `resolve_unverified` accepts superseded `review_id`s (poisoning `check_push` in memory) and escalated commits
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L226-L241).
- **Spec Violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L44-L45) & [L50](file:///tmp/repo/SPEC.md#L50) require `resolve_unverified` to reject non-active/superseded `review_id`s and commits in `EscalationRequired`.
- **Root Cause**: `_apply_resolve_one()` never checks `cstate["active_request_id"] == rid` or `cstate["escalated"]`. Resolving a superseded `PendingUnverified` record succeeds, transitions it to `"Approved"`, and calls `self.index.on_record_updated(rec["commit_sha"], rec)`, overwriting `_approved_cache[sha]` with the superseded record and immediately bypassing `check_push` in memory even while the active review is `Pending` or `NeedsRevision`. Similarly, resolving unverified items on an `EscalationRequired` commit succeeds and strips items before escalation is resolved.
- **Reproduction**:
  ```python
  # Superseded review bypasses check_push in memory:
  ledger.create_request("r1", SHA_A, "claude")
  ledger.record_review("r1", "codex", "Approved", required_unverified=["U1"])
  ledger.create_request("r2", SHA_A, "claude")
  ledger.record_review("r2", "codex", "NeedsRevision")
  ledger.resolve_unverified("r1", "U1", "late evidence")  # Should raise LedgerError!
  assert ledger.check_merge(SHA_A)[0] is False
  assert ledger.check_push(SHA_A)[0] is True  # BYPASS: "Push allowed by r1"

  # Escalated commit allows resolution:
  ledger.create_request("r3", SHA_B, "claude")
  ledger.record_review("r3", "codex", "Approved", required_unverified=["U2"])
  ledger.escalate("r3", "halt")
  ledger.resolve_unverified("r3", "U2", "ev")  # Should raise LedgerError!
  ```

### 6. Recording `PendingUnverified` clears `reopen_pending` and resets `revision_rounds` to `0`
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L143-L152).
- **Spec Violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L29) explicitly mandates that recording `PendingUnverified` MUST NOT clear the `reopen_once` restriction or reset `revision_rounds` back to `0`.
- **Root Cause**: In `_apply_record_one()`, any status other than `"NeedsRevision"` enters the `else:` branch (`ledger.py:150-152`) and unconditionally sets `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`. This lets a commit reopened with `reopen_once` record `PendingUnverified`, supersede it, and gain two fresh `NeedsRevision` rounds instead of immediately re-escalating. It also allows an infinite `NeedsRevision` -> `PendingUnverified` -> `NeedsRevision` loop that never reaches `EscalationRequired`.
- **Reproduction**:
  ```python
  ledger.create_request("r1", SHA_A, "claude")
  ledger.record_review("r1", "codex", "NeedsRevision")
  ledger.create_request("r2", SHA_A, "claude")
  ledger.record_review("r2", "codex", "NeedsRevision")  # EscalationRequired
  ledger.resolve_escalation(SHA_A, "reopen_once", "one last chance")
  ledger.create_request("r3", SHA_A, "claude")
  ledger.record_review("r3", "codex", "Approved", required_unverified=["U1"])  # PendingUnverified
  ledger.create_request("r4", SHA_A, "claude")
  rec4 = ledger.record_review("r4", "codex", "NeedsRevision")
  assert rec4["status"] == "NeedsRevision"  # BUG: should be EscalationRequired
  ```

### 7. Ambiguous short-SHA prefixes silently resolve to the first matching commit
- **Evidence**: [index.py](file:///tmp/repo/index.py#L37-L45).
- **Spec Violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L49) requires raising `LedgerError` whenever a commit prefix matches more than one known commit.
- **Root Cause**: `CommitIndex.resolve_commit_sha()` returns the **first** SHA in `self._commits` where `sha.startswith(ref)` instead of collecting all matches and failing when `len(matches) > 1`. Consequently, `check_merge`, `check_push`, `resolve_escalation`, and `amend` silently operate on an arbitrary first-registered commit (e.g., passing merge/push checks for an unapproved commit because another commit with the same prefix was approved first).
- **Reproduction**:
  ```python
  SHA_1 = "a1b2c3d4e5f60000000000000000000000000001"
  SHA_2 = "a1b2c3d4e5f60000000000000000000000000002"
  ledger.create_request("r1", SHA_1, "claude")
  ledger.record_review("r1", "codex", "Approved")
  ledger.create_request("r2", SHA_2, "claude")
  ledger.record_review("r2", "codex", "NeedsRevision")
  # Both should raise LedgerError, but both silently return (True, "Merge/Push allowed by r1"):
  assert ledger.check_merge("a1b2c3d")[0] is True
  assert ledger.check_push("a1b2c3d")[0] is True
  ```

### 8. Boolean `tier` values (`True` / `False`) are accepted as `tier=1` / `tier=0`
- **Evidence**: [policy.py](file:///tmp/repo/policy.py#L9-L13).
- **Spec Violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L10) requires `tier` to be an exact integer in `{0, 1, 2}` and explicitly requires rejecting `True`/`False` with `LedgerError`.
- **Root Cause**: `validate_tier()` checks `if not isinstance(tier, int) or tier not in (0, 1, 2):`. Because `bool` subclasses `int` in Python (`isinstance(True, int)` is `True`, `True == 1`, `False == 0`), `tier=True` is silently accepted as `tier=1` and `tier=False` as `tier=0` (`self_audit=True`).
- **Reproduction**:
  ```python
  ledger.create_request("r1", SHA_A, "claude")
  rec1 = ledger.record_review("r1", "claude", "Approved", tier=True, independent_session=True)
  assert rec1["tier"] == 1  # BUG: should raise LedgerError

  ledger.create_request("r2", SHA_B, "claude")
  rec2 = ledger.record_review("r2", "claude", "Approved", tier=False)
  assert rec2["tier"] == 0 and rec2["self_audit"] is True  # BUG: should raise LedgerError
  ```

### 9. `required_unverified` accepts bare strings (splitting characters or silently approving `""`) and non-sequence iterables
- **Evidence**: [models.py](file:///tmp/repo/models.py#L50-L63).
- **Spec Violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L43) requires `required_unverified` to be a `list`/`tuple` of non-empty strings and explicitly forbids bare `str`.
- **Root Cause**: `normalize_unverified()` has no `isinstance(items, (list, tuple))` guard. Passing `"U1"` iterates character-by-character into `["U", "1"]`; passing `""` yields `[]` and approves the review; passing a `dict` or `set` is silently accepted; passing a non-iterable like `123` raises `TypeError` instead of `LedgerError`.
- **Reproduction**:
  ```python
  ledger.create_request("r1", SHA_A, "claude")
  rec1 = ledger.record_review("r1", "codex", "Approved", required_unverified="U1")
  assert rec1["required_unverified"] == ["U", "1"]  # BUG: should raise LedgerError

  ledger.create_request("r2", SHA_B, "claude")
  rec2 = ledger.record_review("r2", "codex", "Approved", required_unverified="")
  assert rec2["status"] == "Approved"  # BUG: should raise LedgerError
  ```

---

## Majors

### 1. Underscore-prefixed `review_id`s are silently deleted on save, corrupting the ledger and crashing on reload
- **Evidence**: [storage.py](file:///tmp/repo/storage.py#L32-L38), [L64](file:///tmp/repo/storage.py#L64), and [ledger.py](file:///tmp/repo/ledger.py#L51), [L68](file:///tmp/repo/ledger.py#L68).
- **Root Cause**: `_strip_transient()` recursively strips **all** dict keys starting with `"_"` at every nesting level — including keys inside `state["requests"]` and `state["records"]`. Any valid `review_id` starting with `"_"` (e.g., `"_rev1"`) is deleted on save while `commits[sha]["active_request_id"]` still references it. After reload, the approval disappears and creating a new request for that commit crashes with `KeyError: '_rev1'` at `ledger.py:68`.
- **Reproduction**:
  ```python
  ledger.create_request("_rev1", SHA_A, "claude")
  ledger.record_review("_rev1", "codex", "Approved")
  reloaded = ReviewLedger(db_path)
  assert reloaded.check_merge(SHA_A)[0] is False  # Lost approval!
  reloaded.create_request("rev2", SHA_A, "claude")  # Crashes with KeyError: '_rev1'
  ```

### 2. `escalate()` accepts stale/superseded `review_id`s, enabling an `amend()` escalation bypass and merge/push asymmetry
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L254-L275) and [L327-L331](file:///tmp/repo/ledger.py#L327-L331).
- **Root Cause**: `escalate(review_id, reason)` never verifies `cstate["active_request_id"] == rid`. Escalating a superseded request `r1` sets `cstate["escalated"] = True` and pops `_approved_cache`, while leaving the active request `r2` with `status == "Approved"`. Two further failures follow:
  1. `amend(SHA_A, SHA_B, ...)` never checks `old_cstate["escalated"]`, so it succeeds on the escalated commit and carries `r2`'s approval to `SHA_B`.
  2. Calling `resolve_escalation(SHA_A, "reopen_once", ...)` clears `cstate["escalated"]`, leaving `check_merge(SHA_A)` returning `True` (via `r2["status"] == "Approved"`) while `check_push(SHA_A)` returns `False` in memory (cache was popped) and flips to `True` on reload.
- **Reproduction**:
  ```python
  ledger.create_request("r1", SHA_A, "claude")
  ledger.create_request("r2", SHA_A, "claude")
  ledger.record_review("r2", "codex", "Approved")
  ledger.escalate("r1", "stale dispute")  # Should reject stale r1
  ledger.amend(SHA_A, SHA_B, "carry approval", verified_cmd_ok=True)  # Succeeds from escalated commit!
  ledger.resolve_escalation(SHA_A, "reopen_once", "reopen")
  assert ledger.check_merge(SHA_A)[0] is True and ledger.check_push(SHA_A)[0] is False  # Asymmetric!
  ```

### 3. `create_request()` and `amend()` store short SHA prefixes as separate commits, bypassing `EscalationRequired` and self-amend checks
- **Evidence**: [models.py](file:///tmp/repo/models.py#L24-L30), [ledger.py](file:///tmp/repo/ledger.py#L52), [L323-L325](file:///tmp/repo/ledger.py#L323-L325), [index.py](file:///tmp/repo/index.py#L40-L41).
- **Root Cause**: `create_request()` and `amend()` call `normalize_sha()`, which accepts any hex string of length `>= 7` rather than requiring a canonical 40-char SHA (or rejecting prefix collisions with existing commits). Because `resolve_commit_sha()` returns early on exact `ref in self._commit_set`, registering a 7-char prefix of an escalated 40-char commit creates an un-escalated shadow commit that passes `check_merge`/`check_push` for that prefix. Similarly, `amend(SHA_B, SHA_B[:7], ...)` passes `old_sha != new_sha` and amends a commit onto its own short prefix.
- **Reproduction**:
  ```python
  ledger.create_request("r1", SHA_A, "claude")
  ledger.record_review("r1", "codex", "NeedsRevision")
  ledger.create_request("r2", SHA_A, "claude")
  ledger.record_review("r2", "codex", "NeedsRevision")  # SHA_A is EscalationRequired
  ledger.create_request("r3", SHA_A[:7], "claude")
  ledger.record_review("r3", "codex", "Approved")
  assert ledger.check_merge(SHA_A[:7])[0] is True and ledger.check_push(SHA_A[:7])[0] is True
  ```

### 4. Multiple invalid-input paths raise raw `TypeError`/`AttributeError` instead of `LedgerError`
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L55), [L100](file:///tmp/repo/ledger.py#L100), [policy.py](file:///tmp/repo/policy.py#L21), [models.py](file:///tmp/repo/models.py#L56).
- **Spec Violation**: [SPEC.md](file:///tmp/repo/SPEC.md#L6) mandates that every invariant violation MUST raise `LedgerError(ValueError)`.
- **Root Cause & Reproduction**:
  - `ledger.create_request("r1", SHA_A, "claude", changed_paths=123)` -> `TypeError: 'int' object is not iterable` (`ledger.py:55`).
  - `ledger.create_request("r2", SHA_A, "claude", changed_paths=[123])` or `changed_paths=b"security/a.py"` -> `AttributeError: 'int' object has no attribute 'strip'` (`policy.py:21`, called before element validation).
  - `ledger.record_review("r1", "codex", [])` (unhashable verdict against `frozenset` `VALID_VERDICTS`) -> `TypeError: unhashable type: 'list'` (`ledger.py:100`).
  - `ledger.record_review("r1", "codex", "Approved", required_unverified=123)` -> `TypeError: 'int' object is not iterable` (`models.py:56`).

### 5. `amend()` misses target-commit state hygiene and allows unlimited fan-out amends from one approval
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L327-L374).
- **Root Cause**:
  1. **No `Pending` superseding / `reopen_pending` cleanup on `new_commit_sha`**: If `new_commit_sha` already has an active `Pending` request `r_b`, `amend()` replaces `active_request_id` without marking `r_b["status"] = "Superseded"` (inconsistent with [SPEC.md](file:///tmp/repo/SPEC.md#L13)), and does not reset `new_cstate["reopen_pending"]`. It also allows overwriting a `NeedsRevision` rejection already recorded on `new_commit_sha`.
  2. **Unlimited fan-out from one approved review**: `amend(SHA_A, SHA_B, ...)` and `amend(SHA_A, SHA_C, ...)` both succeed because `source_rec` is never marked as already amended, allowing one approval on `SHA_A` to mint arbitrary approved commits (at tension with [SPEC.md](file:///tmp/repo/SPEC.md#L37): "At most 1 amend per approved review").
  3. **Source escalation unchecked**: As shown in Major #2, `old_cstate["escalated"]` is never checked.
- **Reproduction**:
  ```python
  ledger.create_request("r1", SHA_A, "claude")
  ledger.record_review("r1", "codex", "Approved")
  ledger.create_request("r_b", SHA_B, "claude")  # Pending
  ledger.amend(SHA_A, SHA_B, "amend 1", verified_cmd_ok=True)
  ledger.amend(SHA_A, SHA_C, "amend 2", verified_cmd_ok=True)  # Fan-out succeeds
  assert ledger.state["requests"]["r_b"]["status"] == "Pending"  # Never marked Superseded
  ```

---

## Minors

1. **`normalize_sha()` lacks a 40-character upper bound** ([models.py](file:///tmp/repo/models.py#L24-L30)): Accepts hex strings longer than 40 characters (e.g., 50 hex chars), conflicting with [SPEC.md](file:///tmp/repo/SPEC.md#L49) ("full 40-char commit SHA or an unambiguous prefix (>= 7 hex chars)").
2. **`normalize_path()` edge cases** ([models.py](file:///tmp/repo/models.py#L33-L39)):
   - `posixpath.normpath("security/")` and `posixpath.normpath("security/.")` strip the trailing slash and return `"security"`, which will **not** match `PROTECTED_PREFIXES = ("security/", "auth/", "infra/")` even after fixing Blocker #3 unless exact directory names are also checked.
   - Paths with excess `..` escaping repo root (e.g., `"a/../../security/x.py"`) normalize to `"../security/x.py"`, which bypasses prefix matching instead of being rejected as invalid repo-relative paths.
   - `"/"` normalizes to `""` (empty string) without raising `LedgerError`.
3. **`check_push(..., allow_tier0=...)` accepts non-boolean truthy values** ([ledger.py](file:///tmp/repo/ledger.py#L395), [L405](file:///tmp/repo/ledger.py#L405)): Passing `allow_tier0="false"` evaluates truthy and permits pushing a `tier=0` self-audit approval.
4. **`JsonStore.save()` leaks raw `OSError` on `mkdir`/`mkstemp` and `load()` skips inner schema checks** ([storage.py](file:///tmp/repo/storage.py#L54-L65)): `self.path.parent.mkdir(...)` (line 63) and `tempfile.mkstemp(...)` (line 65) sit outside the `try ... except OSError` block, so unwritable parent paths raise raw `OSError` instead of `LedgerError`. Similarly, `load()` only verifies top-level dict types; malformed nested entries raise `KeyError`/`TypeError` on later calls.
5. **`resolve_unverified()` allows mutating `NeedsRevision` records and doesn't clear `revision_rounds`/`reopen_pending` on `PendingUnverified -> Approved`** ([ledger.py](file:///tmp/repo/ledger.py#L233-L240)): If `required_unverified` was attached to a `NeedsRevision` record, `resolve_unverified()` mutates it despite `status != "PendingUnverified"`. Also, once Blocker #6 is fixed so `PendingUnverified` preserves `revision_rounds`/`reopen_pending`, transitioning from `PendingUnverified` to `Approved` upon resolving the final item should explicitly reset those counters.
6. **Baseline test suite gaps** ([test_ledger.py](file:///tmp/repo/test_ledger.py#L17-L183)): All 20 baseline tests pass while exercising none of the adversarial or persistence boundaries required by [SPEC.md](file:///tmp/repo/SPEC.md) (no reload tests after supersede or amend, no path-traversal tests, no boolean `tier` tests, no ambiguous short-SHA tests, no `record_batch` rollback tests with `"resolve"` ops, no `PendingUnverified`-after-`reopen_once` tests, no bare-string `required_unverified` tests, and no superseded/escalated `resolve_unverified` tests).

---

Verdict: NEEDS_REVISION

