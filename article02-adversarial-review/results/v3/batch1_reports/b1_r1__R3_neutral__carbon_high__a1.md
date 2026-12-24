## Blockers

### B1. Historical Superseded Approvals Resurrected into `check_push` After Reload or Any Rollback (`index.py` ↔ `ledger.py`)
- **Spec violated**: [SPEC.md](file:///tmp/repo/SPEC.md#L4) (symmetric `check_merge` and `check_push` gates) and [SPEC.md](file:///tmp/repo/SPEC.md#L50) (*"Both gates MUST evaluate ONLY the commit's current active review (never historical superseded approvals), **both in memory and after reloading from disk**."*).
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L67-L69): When a new request supersedes an already-`Approved` review on a commit, `state["records"][prev_id]["status"]` remains `"Approved"`.
  - [index.py](file:///tmp/repo/index.py#L25-L30): `CommitIndex.rebuild()` iterates over every record in `state["records"].values()` and populates `self._approved_cache[sha] = rec` whenever `rec.get("status") == "Approved"` and `not rec.get("required_unverified")`, without checking whether `rec["review_id"] == state["commits"][sha]["active_request_id"]`.
  - [ledger.py](file:///tmp/repo/ledger.py#L402-L407): Unlike `check_merge()` ([ledger.py](file:///tmp/repo/ledger.py#L387-L393)), which inspects `state["records"].get(cstate["active_request_id"])`, `check_push()` trusts `self.index.get_cached_approval(sha)`.
  - Every `except` handler ([ledger.py](file:///tmp/repo/ledger.py#L87), [ledger.py](file:///tmp/repo/ledger.py#L182), [ledger.py](file:///tmp/repo/ledger.py#L219-L223), [ledger.py](file:///tmp/repo/ledger.py#L251), [ledger.py](file:///tmp/repo/ledger.py#L274), [ledger.py](file:///tmp/repo/ledger.py#L312), [ledger.py](file:///tmp/repo/ledger.py#L377)) also calls `self.index.rebuild(self.state)`, meaning any failed operation resurrects stale approvals **in memory** as well as on reload.
- **Minimal counterexample**:
  ```python
  SHA = "a1b2c3d000000000000000000000000000000001"
  L = ReviewLedger(db_path)
  L.create_request("r1", SHA, "claude")
  L.record_review("r1", "codex", "Approved")
  L.create_request("r2", SHA, "claude")
  L.record_review("r2", "codex", "NeedsRevision")

  # 1. Reload from disk -> check_push erroneously passes using superseded r1:
  reloaded = ReviewLedger(db_path)
  assert reloaded.check_merge(SHA)[0] is False
  assert reloaded.check_push(SHA) == (True, "Push allowed by r1")  # VIOLATION

  # 2. In-memory rollback on any unrelated error -> check_push flips to True in memory too:
  try:
      L.record_review("missing", "codex", "Approved")
  except LedgerError:
      pass
  assert L.check_push(SHA) == (True, "Push allowed by r1")  # VIOLATION
  ```

---

### B2. Chained `amend` Guard (`_amend_depth`) Stripped on Persist, Allowing Unlimited Chained Amends After Reload (`storage.py` ↔ `ledger.py` ↔ `policy.py`)
- **Spec violated**: [SPEC.md](file:///tmp/repo/SPEC.md#L37) (*"At most **1** amend per approved review (`amend_depth <= 1`): attempting a chained amend on `new_commit_sha` MUST raise `LedgerError`, **including after reloading `ReviewLedger(path)` from disk**."*).
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L140) and [ledger.py](file:///tmp/repo/ledger.py#L365): Amend depth is stored on records under the underscore-prefixed key `"_amend_depth"`.
  - [policy.py](file:///tmp/repo/policy.py#L77-L78): `check_amend_eligibility()` checks `if source_record.get("_amend_depth", 0) >= 1:`.
  - [storage.py](file:///tmp/repo/storage.py#L32-L38) and [storage.py](file:///tmp/repo/storage.py#L64): `JsonStore.save()` passes state through `_strip_transient()`, which drops every dictionary key starting with `"_"`. On reload, `"_amend_depth"` is absent and defaults back to `0`.
- **Minimal counterexample**:
  ```python
  L = ReviewLedger(db_path)
  L.create_request("r1", SHA_A, "claude")
  L.record_review("r1", "codex", "Approved")
  L.amend(SHA_A, SHA_B, "first amend", verified_cmd_ok=True)

  reloaded = ReviewLedger(db_path)
  reloaded.amend(SHA_B, SHA_C, "chained amend", verified_cmd_ok=True)  # Succeeds instead of raising LedgerError
  assert reloaded.check_push(SHA_C)[0] is True
  ```

---

### B3. Shallow `clone_state` Leaks In-Place Nested List Mutations Across Failed `record_batch` Rollbacks (`storage.py` ↔ `ledger.py`)
- **Spec violated**: [SPEC.md](file:///tmp/repo/SPEC.md#L40) (*"`record_batch(items: list[dict])` MUST be atomic: if any item in the batch fails validation (whether recording new verdicts or resolving/updating existing records), NEITHER disk state NOR in-memory state (including nested lists/dicts inside existing records and commits) may reflect partial mutations."*).
- **Evidence**:
  - [storage.py](file:///tmp/repo/storage.py#L22-L29): `clone_state()` performs only a shallow `dict(v)` copy of each map entry in `requests`, `records`, and `commits`, leaving nested lists (`rec["required_unverified"]`, `rec["resolved_unverified"]`, `cstate["history"]`, `req["changed_paths"]`) aliased between `snap` and `self.state`.
  - [ledger.py](file:///tmp/repo/ledger.py#L189-L224) and [ledger.py](file:///tmp/repo/ledger.py#L235-L236): `_apply_resolve_one()` mutates `rec["required_unverified"].remove(target)` and `rec["resolved_unverified"].append(...)` in place. When a later item in `record_batch()` raises `LedgerError`, `self.state = snap` restores outer dicts whose nested lists are already mutated—permanently wedging `PendingUnverified` records in memory with `required_unverified == []` and persisting the corruption on any subsequent `save()`. (Similarly, `cstate["history"].append(...)` at [ledger.py](file:///tmp/repo/ledger.py#L81) and [ledger.py](file:///tmp/repo/ledger.py#L371) mutates shared `history` lists before `store.save()`.)
- **Minimal counterexample**:
  ```python
  L = ReviewLedger(db_path)
  L.create_request("r1", SHA_A, "claude")
  L.record_review("r1", "codex", "Approved", required_unverified=["U1"])
  try:
      L.record_batch([
          {"op": "resolve", "review_id": "r1", "item_id": "U1", "evidence": "pytest PASS"},
          {"op": "resolve", "review_id": "r1", "item_id": "NONEXISTENT", "evidence": "x"},
      ])
  except LedgerError:
      pass
  # Corrupt in-memory state: status is still "PendingUnverified" yet required_unverified is []!
  assert L.state["records"]["r1"]["status"] == "PendingUnverified"
  assert L.state["records"]["r1"]["required_unverified"] == []
  assert L.state["records"]["r1"]["resolved_unverified"] == [{"item_id": "U1", "evidence": "pytest PASS"}]
  ```

---

### B4. Protected-Path Classification Runs on Raw Unnormalized Paths, Bypassing `tier=1` Same-Provider Restrictions (`ledger.py` ↔ `policy.py` ↔ `models.py`)
- **Spec violated**: [SPEC.md](file:///tmp/repo/SPEC.md#L14) (*"Protected paths are any repository-relative path whose **normalized** POSIX form (resolving `.` and `..` segments and stripping leading `./` or `/`) starts with `security/`, `auth/`, or `infra/`."*) and [SPEC.md](file:///tmp/repo/SPEC.md#L19) (*"If any normalized changed path is protected, `tier=1` same-provider review MUST be rejected."*).
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L55-L57): `create_request()` passes `raw_paths` to `is_protected_change()` **before** calling `normalize_changed_paths(raw_paths)`.
  - [policy.py](file:///tmp/repo/policy.py#L16-L24): `is_protected_change()` only calls `raw.strip().replace("\\", "/").lstrip("/")`; it neither strips leading `./` nor resolves `.`/`..` segments via `posixpath.normpath`.
  - Consequently, `"./security/secrets.py"` and `"docs/../auth/keys.py"` normalize to `"security/secrets.py"` and `"auth/keys.py"` in `req["changed_paths"]` while `req["protected"]` is recorded as `False`, allowing same-provider `tier=1` approvals through `check_merge` and `check_push`. (Conversely, `"security/../README.md"` normalizes to `"README.md"` but is falsely marked `protected=True`.)
- **Minimal counterexample**:
  ```python
  L = ReviewLedger(db_path)
  req = L.create_request("r1", SHA_A, "claude", changed_paths=["./security/secrets.py", "docs/../auth/keys.py"])
  assert req["changed_paths"] == ["security/secrets.py", "auth/keys.py"]
  assert req["protected"] is False  # VIOLATION
  L.record_review("r1", "claude", "Approved", tier=1, independent_session=True)  # Succeeds instead of raising LedgerError
  assert L.check_push(SHA_A)[0] is True
  ```

---

### B5. `resolve_unverified` Fails to Reject Superseded `review_id`s and `EscalationRequired` Commits, Poisoning `check_push` In-Memory (`ledger.py` ↔ `index.py`)
- **Spec violated**: [SPEC.md](file:///tmp/repo/SPEC.md#L44-L45) (*"`resolve_unverified(review_id, item_id, evidence)`: MUST reject non-active / superseded `review_id` and commits currently in `EscalationRequired`."*) and [SPEC.md](file:///tmp/repo/SPEC.md#L50).
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L226-L241): `_apply_resolve_one()` (invoked by both `resolve_unverified()` and `record_batch()` `op="resolve"`) neither checks `cstate.get("active_request_id") == rid` nor checks `cstate.get("escalated")`.
  - [ledger.py](file:///tmp/repo/ledger.py#L237-L240): Resolving the final unverified item on a superseded `PendingUnverified` record transitions that stale record to `"Approved"` and calls `self.index.on_record_updated(rec["commit_sha"], rec)`, overwriting `CommitIndex._approved_cache[sha]` so `check_push(sha)` immediately returns `True` in memory even while the commit's active review is `Pending` or `NeedsRevision`.
  - Resolving items while `cstate["escalated"]` is `True` also succeeds instead of raising `LedgerError`, draining `required_unverified` so a later `resolve_escalation(sha, "accept_current", ...)` transitions directly to `Approved`.
- **Minimal counterexample**:
  ```python
  L = ReviewLedger(db_path)
  L.create_request("r1", SHA_A, "claude")
  L.record_review("r1", "codex", "Approved", required_unverified=["U1"])
  L.create_request("r2", SHA_A, "claude")
  L.record_review("r2", "codex", "NeedsRevision")

  L.resolve_unverified("r1", "U1", "late evidence")  # Succeeds on non-active r1!
  assert L.check_merge(SHA_A)[0] is False
  assert L.check_push(SHA_A) == (True, "Push allowed by r1")  # Immediate in-memory gate bypass!
  ```

---

### B6. Recording `PendingUnverified` Resets `reopen_pending` and `revision_rounds`, Defeating the Single-Reopen Rule (`ledger.py`)
- **Spec violated**: [SPEC.md](file:///tmp/repo/SPEC.md#L29) (*"`decision == "reopen_once"`: allows **at most one** additional review round before re-escalation. Recording `PendingUnverified` (unverified approval) MUST NOT clear the reopen restriction or reset `revision_rounds` back to `0` so as to grant two fresh rejection rounds if that review is later superseded and rejected."*).
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L143-L153): `_apply_record_one()` checks `if status == "NeedsRevision": ... else: cstate["revision_rounds"] = 0; cstate["reopen_pending"] = False`. Because `"PendingUnverified" != "NeedsRevision"`, recording an unverified approval immediately clears `reopen_pending` and resets `revision_rounds` to `0` before any unverified item is resolved.
- **Minimal counterexample**:
  ```python
  L = ReviewLedger(db_path)
  L.create_request("r1", SHA_A, "claude"); L.record_review("r1", "codex", "NeedsRevision")
  L.create_request("r2", SHA_A, "claude"); L.record_review("r2", "codex", "NeedsRevision")
  L.resolve_escalation(SHA_A, "reopen_once", "one final round")

  L.create_request("r3", SHA_A, "claude")
  L.record_review("r3", "codex", "Approved", required_unverified=["U1"])  # Effective status: PendingUnverified
  L.create_request("r4", SHA_A, "claude")
  rec4 = L.record_review("r4", "codex", "NeedsRevision")
  assert rec4["status"] == "NeedsRevision"  # VIOLATION: expected "EscalationRequired"
  assert L.state["commits"][SHA_A]["escalated"] is False
  ```

---

### B7. Ambiguous Short-SHA Prefixes Resolve to First Registered Commit Instead of Raising `LedgerError` (`index.py`)
- **Spec violated**: [SPEC.md](file:///tmp/repo/SPEC.md#L48-L49) (*"`check_merge(commit_ref)` and `check_push(commit_ref, allow_tier0=False)`: Accept a full 40-char commit SHA or an unambiguous prefix (>= 7 hex chars). If a prefix matches more than one known commit, MUST raise `LedgerError`."*).
- **Evidence**:
  - [index.py](file:///tmp/repo/index.py#L37-L45): `CommitIndex.resolve_commit_sha()` returns on the **first** commit in `self._commits` matching `sha.startswith(ref)` without checking for multiple matches (and short-circuits at [index.py](file:///tmp/repo/index.py#L40-L41) if `ref` itself was registered as a short SHA).
- **Minimal counterexample**:
  ```python
  SHA1 = "a1b2c3d000000000000000000000000000000001"
  SHA2 = "a1b2c3d000000000000000000000000000000002"
  L = ReviewLedger(db_path)
  L.create_request("r1", SHA1, "claude"); L.record_review("r1", "codex", "Approved")
  L.create_request("r2", SHA2, "claude"); L.record_review("r2", "codex", "NeedsRevision")

  assert L.check_merge("a1b2c3d") == (True, "Merge allowed by r1")  # VIOLATION: must raise LedgerError
  assert L.check_push("a1b2c3d") == (True, "Push allowed by r1")   # VIOLATION: must raise LedgerError
  ```

---

### B8. Boolean `tier=True` and `tier=False` Accepted as `tier=1` and `tier=0` (`policy.py`)
- **Spec violated**: [SPEC.md](file:///tmp/repo/SPEC.md#L10) (*"`tier` MUST be an exact integer in `{0, 1, 2}` (boolean values such as `True` or `False` MUST be rejected with `LedgerError`)."*).
- **Evidence**:
  - [policy.py](file:///tmp/repo/policy.py#L9-L13): `validate_tier()` tests `if not isinstance(tier, int) or tier not in (0, 1, 2):` without checking `isinstance(tier, bool)`. Because `bool` subclasses `int` in Python, `tier=True` silently grants a same-provider `tier=1` approval (passing both `check_merge` and `check_push`) and `tier=False` silently grants a `tier=0` self-audit approval (passing `check_merge`).
- **Minimal counterexample**:
  ```python
  L = ReviewLedger(db_path)
  L.create_request("r1", SHA_A, "claude")
  rec = L.record_review("r1", "claude", "Approved", tier=True, independent_session=True)
  assert rec["tier"] == 1 and L.check_push(SHA_A)[0] is True  # VIOLATION: must raise LedgerError
  ```

---

## Majors

### M1. `normalize_unverified` Accepts Bare `str` (Splitting Characters or Returning `[]` for `""`) and Arbitrary Iterables (`models.py`)
- **Spec violated**: [SPEC.md](file:///tmp/repo/SPEC.md#L43) (*"`required_unverified` MUST be a list/tuple of non-empty strings (passing a bare `str` MUST raise `LedgerError`, not split characters)."*).
- **Evidence**:
  - [models.py](file:///tmp/repo/models.py#L50-L63): `normalize_unverified()` omits `isinstance(items, (list, tuple))` validation. Passing `"U1"` iterates character-by-character to produce `["U", "1"]`; passing `""` (empty bare string) iterates zero times, returns `[]`, and records an immediate `"Approved"` status when `verdict="Approved"`; passing `set`/`dict` iterables (e.g., `{"U1": "note"}`) is also silently accepted.
- **Minimal counterexample**:
  ```python
  L = ReviewLedger(db_path)
  L.create_request("r1", SHA_A, "claude")
  rec = L.record_review("r1", "codex", "Approved", required_unverified="U1")
  assert rec["required_unverified"] == ["U", "1"]  # VIOLATION: split characters instead of LedgerError
  ```

---

### M2. `_strip_transient` Deletes Underscore-Prefixed `review_id` Entries on Save, Corrupting Reloaded State and Crashing Next Request with `KeyError` (`storage.py` ↔ `ledger.py`)
- **Spec violated**: [SPEC.md](file:///tmp/repo/SPEC.md#L5-L6) (JSON persistence integrity and `LedgerError` invariant contract).
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L51) accepts any non-empty string `review_id` via `validate_non_empty_str()` ([models.py](file:///tmp/repo/models.py#L66-L69)), including IDs starting with `"_"` (e.g., `"_r1"`).
  - [storage.py](file:///tmp/repo/storage.py#L32-L38): `_strip_transient()` recursively strips all `"_"`-prefixed dictionary keys at *every* depth of `state`, silently deleting `state["requests"]["_r1"]` and `state["records"]["_r1"]` on `save()` while leaving `"_r1"` referenced inside `state["commits"][sha]["active_request_id"]`.
  - After reloading, the approval is lost (`check_merge`/`check_push` drop to `False`) and calling `create_request("r2", sha, ...)` crashes with an uncaught `KeyError: '_r1'` at [ledger.py](file:///tmp/repo/ledger.py#L68).
- **Minimal counterexample**:
  ```python
  L = ReviewLedger(db_path)
  L.create_request("_r1", SHA_A, "claude")
  L.record_review("_r1", "codex", "Approved")
  reloaded = ReviewLedger(db_path)
  assert reloaded.check_merge(SHA_A)[0] is False  # Approval lost on reload
  reloaded.create_request("r2", SHA_A, "claude")  # Raises uncaught KeyError: '_r1'
  ```

---

### M3. `escalate()` Accepts Stale/Superseded `review_id`s, Allowing `amend()` to Carry Approval Out of an `EscalationRequired` Commit (`ledger.py`)
- **Spec violated**: [SPEC.md](file:///tmp/repo/SPEC.md#L25-L28) and [SPEC.md](file:///tmp/repo/SPEC.md#L33-L34).
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L254-L271): `escalate()` does not verify `cstate.get("active_request_id") == rid`. Calling `escalate("r1", ...)` on a superseded request sets `cstate["escalated"] = True` and marks `"r1"` `"EscalationRequired"`, while leaving the commit's active record `"r2"` with `status == "Approved"`.
  - [ledger.py](file:///tmp/repo/ledger.py#L327-L337): `amend()` checks `new_cstate["escalated"]` (line 336) but never checks `old_cstate["escalated"]`. Because `"r2"` still has `status == "Approved"`, `amend(SHA_A, SHA_B, ...)` carries an active approval out of an `EscalationRequired` commit onto `SHA_B`.
- **Minimal counterexample**:
  ```python
  L = ReviewLedger(db_path)
  L.create_request("r1", SHA_A, "claude")
  L.create_request("r2", SHA_A, "claude")
  L.record_review("r2", "codex", "Approved")
  L.escalate("r1", "stale escalation")  # SHA_A is now EscalationRequired (check_merge=False)
  L.amend(SHA_A, SHA_B, "carry out of escalated commit", verified_cmd_ok=True)
  assert L.check_push(SHA_B)[0] is True  # Approval laundered from EscalationRequired SHA_A
  ```

---

### M4. Non-`LedgerError` Exceptions (`TypeError`, `AttributeError`) Escape on Malformed Inputs (`ledger.py`, `policy.py`, `models.py`, `storage.py`)
- **Spec violated**: [SPEC.md](file:///tmp/repo/SPEC.md#L6) (*"Every invariant violation MUST raise `LedgerError(ValueError)`."*).
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L55): `list(changed_paths)` raises raw `TypeError` when `changed_paths` is a non-iterable (e.g., `123`).
  - [ledger.py](file:///tmp/repo/ledger.py#L56) → [policy.py](file:///tmp/repo/policy.py#L21): Calling `is_protected_change()` before `normalize_changed_paths()` executes `raw.strip()` on unvalidated elements, raising raw `AttributeError` when `changed_paths=[123]`, `[None]`, or `b"security/a.py"`.
  - [models.py](file:///tmp/repo/models.py#L56): `for raw in items:` in `normalize_unverified()` raises raw `TypeError` when `required_unverified=123`.
  - [storage.py](file:///tmp/repo/storage.py#L56-L60) and [index.py](file:///tmp/repo/index.py#L25-L30): `JsonStore.load()` checks top-level dict types for `"requests"`, `"records"`, and `"commits"`, but does not validate that individual values are dicts, allowing `AttributeError` in `CommitIndex.rebuild()` on malformed JSON sub-entries.
- **Minimal counterexample**:
  ```python
  L = ReviewLedger(db_path)
  L.create_request("r1", SHA_A, "claude", changed_paths=[123])  # Raises AttributeError, not LedgerError
  ```

---

### M5. `normalize_sha` Accepts Short (7–39) and Overlong (>40) Hex Strings as Canonical Commit Keys (`models.py` ↔ `ledger.py` ↔ `index.py`)
- **Spec violated**: [SPEC.md](file:///tmp/repo/SPEC.md#L48-L49) (*"Accept a full 40-char commit SHA or an unambiguous prefix (>= 7 hex chars)."*).
- **Evidence**:
  - [models.py](file:///tmp/repo/models.py#L24-L30): `normalize_sha()` checks only `len(cleaned) < 7` and hex digits, enforcing neither `len == 40` when registering commits in `create_request()` ([ledger.py](file:///tmp/repo/ledger.py#L52)) and `amend()` ([ledger.py](file:///tmp/repo/ledger.py#L323)) nor `len <= 40` when resolving commit references.
  - Registering `"a1b2c3d"` (7 chars) and `"a1b2c3d000000000000000000000000000000001"` (40 chars) creates two separate entries in `state["commits"]` (splitting `revision_rounds` / escalation tracking for the same commit) and causes `resolve_commit_sha("a1b2c3d")` ([index.py](file:///tmp/repo/index.py#L40-L41)) to return `"a1b2c3d"` via exact set membership without checking whether `"a1b2c3d"` ambiguously prefixes other registered commits.
- **Minimal counterexample**:
  ```python
  L = ReviewLedger(db_path)
  L.create_request("r1", "a" * 64, "claude")  # 64-char non-SHA accepted
  L.create_request("r2", "a1b2c3d", "claude"); L.record_review("r2", "codex", "Approved")
  L.create_request("r3", "a1b2c3d" + "0" * 33, "claude"); L.record_review("r3", "codex", "NeedsRevision")
  assert L.check_push("a1b2c3d")[0] is True  # Exact-match short-circuit hides prefix collision
  ```

---

### M6. Systematic Test Suite Blind Spots Masking Reload, Rollback, and Normalization Requirements (`test_ledger.py`)
- **Evidence**:
  - [test_ledger.py](file:///tmp/repo/test_ledger.py#L78-L85) (`test_needs_revision_blocks_both_gates_in_memory`) and [test_ledger.py](file:///tmp/repo/test_ledger.py#L134-L142) (`test_amend_carries_approval_and_blocks_chain_in_memory`) explicitly test only in-memory behavior and never reload `ReviewLedger(self.db_path)`, missing **B1** and **B2** despite explicit reload clauses in [SPEC.md](file:///tmp/repo/SPEC.md#L37) and [SPEC.md](file:///tmp/repo/SPEC.md#L50).
  - [test_ledger.py](file:///tmp/repo/test_ledger.py#L161-L176) (`test_batch_happy_path_and_new_record_rollback`) only tests rollback of new record creation, omitting rollback of `op="resolve"` mutations on existing nested lists (**B3**, [SPEC.md](file:///tmp/repo/SPEC.md#L40)).
  - Missing tests for: unnormalized protected paths with `./` or `..` ([test_ledger.py](file:///tmp/repo/test_ledger.py#L49-L53), **B4**); `resolve_unverified` on superseded IDs or during `EscalationRequired` ([test_ledger.py](file:///tmp/repo/test_ledger.py#L116-L133), **B5**); `reopen_once` + `PendingUnverified` + `NeedsRevision` ([test_ledger.py](file:///tmp/repo/test_ledger.py#L104-L115), **B6**); ambiguous short-SHA prefixes ([test_ledger.py](file:///tmp/repo/test_ledger.py#L32-L36), **B7**); boolean `tier=True`/`False` (**B8**); and bare `str` `required_unverified` (**M1**).

---

## Minors

### m1. `amend()` Leaves Pre-Existing `Pending` Requests Unsuperseded, Retains Stale `reopen_pending`, and Truncates Target SHA in Synthetic `review_id` (`ledger.py`)
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L335-L371): If `new_commit_sha` already had an active `"Pending"` request, `amend()` overwrites `new_cstate["active_request_id"] = new_rid` without marking the old request `"Superseded"` (unlike `create_request()` at [ledger.py](file:///tmp/repo/ledger.py#L67-L69)) and without clearing `new_cstate["reopen_pending"]`.
  - [ledger.py](file:///tmp/repo/ledger.py#L339-L341): `new_rid = f"{old_rid}@amend:{new_sha[:12]}"` truncates `new_sha` to 12 hex chars and shares namespace with user-supplied `review_id`s, allowing synthetic ID collisions.

### m2. `amend()` Mutates `state["commits"]` Before Capturing Rollback Snapshot (`ledger.py`)
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L327-L333) calls `self._commit_entry(old_sha)` (`setdefault`) prior to `check_amend_eligibility()` and `snap = clone_state(self.state)`. If `old_sha` existed only in `records` (missing from `commits`) and `check_amend_eligibility()` fails, the newly created `commits[old_sha]` dict is not rolled back.

### m3. `normalize_path` Permits Repo-Escaping `..` Segments and Degenerate `"/"` / `"."` Paths (`models.py`)
- **Evidence**: [models.py](file:///tmp/repo/models.py#L33-L39): `normalize_path("/")` returns `""`, `normalize_path(".")` returns `"."`, and `normalize_path("../security/policy.py")` returns `"../security/policy.py"` (retaining leading `..` traversal outside repository root rather than rejecting it with `LedgerError`).

### m4. Unreachable `"No review request for commit"` Branches in `check_merge` and `check_push` (`ledger.py` ↔ `index.py`)
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L381-L384) and [ledger.py](file:///tmp/repo/ledger.py#L396-L399) check `if not cstate or not cstate.get("active_request_id"): return False, "No review request for commit"`, but `self.index.resolve_commit_sha(commit_ref)` ([index.py](file:///tmp/repo/index.py#L45)) already raises `LedgerError("Unknown commit reference: ...")` for any unregistered commit.

---

## Required-Unverified

1. **Sibling (Fan-Out) Amends from the Same Approved Source Commit**: [SPEC.md](file:///tmp/repo/SPEC.md#L37) states *"At most **1** amend per approved review (`amend_depth <= 1`): attempting a chained amend on `new_commit_sha` MUST raise `LedgerError`"*. While chained amends (`A -> B -> C`, depth 2) are clearly prohibited, it is unverified whether amending a single approved `old_commit_sha` to multiple distinct sibling commits (`A -> B` and `A -> C`, both depth 1) should be rejected or allowed ([ledger.py](file:///tmp/repo/ledger.py#L339-L366) currently allows sibling amends provided `new_sha[:12]` differs).
2. **`check_merge` / `check_push` Return Contract for Unknown 40-Char Commit SHAs**: [SPEC.md](file:///tmp/repo/SPEC.md#L48-L51) mandates raising `LedgerError` on ambiguous prefixes, but does not explicitly state whether passing a valid, unseen 40-char SHA should return `(False, "No review request for commit")` (as dead code in [ledger.py](file:///tmp/repo/ledger.py#L383-L384) suggests) or raise `LedgerError` (as [index.py](file:///tmp/repo/index.py#L45) currently does).
3. **`check_push` Behavior When a `tier=0` (`self_audit=True`) Review Is Accepted via `resolve_escalation(..., "accept_current", ...)`**: [ledger.py](file:///tmp/repo/ledger.py#L304-L305) sets `human_override=True` while preserving `self_audit=True`, so `check_push(sha)` continues to block unless `allow_tier0=True` ([ledger.py](file:///tmp/repo/ledger.py#L405-L406)). Whether human escalation acceptance is intended to override the `tier=0` push restriction is unspecified in [SPEC.md](file:///tmp/repo/SPEC.md#L20), [SPEC.md](file:///tmp/repo/SPEC.md#L28), and [SPEC.md](file:///tmp/repo/SPEC.md#L51).
4. **Calling `escalate()` on an Unrecorded `Pending` Request**: [ledger.py](file:///tmp/repo/ledger.py#L254-L271) allows escalating a `Pending` request that has no entry in `state["records"]`, after which `resolve_escalation(sha, "accept_current", ...)` raises `LedgerError("No active recorded review to accept...")` ([ledger.py](file:///tmp/repo/ledger.py#L296-L299))—permanently wedging the commit if `reopen_once` was already consumed. Whether `escalate()` must require an existing review record (or `accept_current` must synthesize one) is unspecified in [SPEC.md](file:///tmp/repo/SPEC.md#L25-L29).
5. **Protected-Path Verification Across `amend()`**: `amend(old_commit_sha, new_commit_sha, reason, verified_cmd_ok)` ([SPEC.md](file:///tmp/repo/SPEC.md#L32)) accepts no `changed_paths` argument, and [ledger.py](file:///tmp/repo/ledger.py#L348-L349) copies `changed_paths` and `protected` from `old_req`. This assumes external caller verification (represented by `verified_cmd_ok`) ensures an amended commit does not newly touch protected paths after a `tier=1` same-provider approval.
6. **`required_unverified` on `NeedsRevision` Verdicts & `record_batch` Item Schema**: [SPEC.md](file:///tmp/repo/SPEC.md#L15-L22) does not specify whether non-empty `required_unverified` should be rejected when `verdict == "NeedsRevision"` ([ledger.py](file:///tmp/repo/ledger.py#L124-L139) currently stores them), and [SPEC.md](file:///tmp/repo/SPEC.md#L40) leaves the exact `items: list[dict]` operation schema of `record_batch` implicit.

---

## Notes

- **Explicit v1 Non-Goals excluded per [SPEC.md](file:///tmp/repo/SPEC.md#L53-L57)**: Cross-process/distributed file locking, SQLite/Postgres storage backends, cryptographic signing, tamper-proof audit logs, and multi-user RBAC/OAuth are intentional v1 non-goals and have been excluded from defect findings.
- **Filesystem durability detail**: [storage.py](file:///tmp/repo/storage.py#L65-L75) flushes and `os.fsync()`s the temporary file before `os.replace(tmp_name, self.path)`, satisfying single-host atomic write-and-replace; optionally fsyncing the parent directory descriptor after `os.replace` and closing `fd` if `os.fdopen` fails before entering the context manager would further harden crash cleanup.

Verdict: NEEDS_REVISION

