## Blockers

### B1. `check_push` evaluates historical superseded approvals after reload (and on out-of-band updates), breaking gate symmetry
- **Spec Reference:** [SPEC.md](file:///tmp/repo/SPEC.md#L48-L51) — *"Both gates MUST evaluate ONLY the commit's current active review (never historical superseded approvals), **both in memory and after reloading from disk**."*
- **Evidence:**
  - [index.py](file:///tmp/repo/index.py#L25-L30): `CommitIndex.rebuild()` iterates over every record in `state["records"].values()` and caches `self._approved_cache[sha] = rec` whenever `rec.get("status") == "Approved"` without checking whether `rec["review_id"] == state["commits"][sha]["active_request_id"]`.
  - [ledger.py](file:///tmp/repo/ledger.py#L395-L407): Unlike `check_merge` ([ledger.py](file:///tmp/repo/ledger.py#L387-L393)), `check_push` reads `self.index.get_cached_approval(sha)` instead of resolving `cstate["active_request_id"]`.
- **Minimal Counterexample:**
  ```python
  ledger = ReviewLedger(db_path)
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved")
  ledger.create_request("rev-2", SHA_A, "claude")  # rev-2 is now active & Pending (or record NeedsRevision)
  reloaded = ReviewLedger(db_path)
  reloaded.check_merge(SHA_A)  # -> (False, 'Active review request is Pending')
  reloaded.check_push(SHA_A)   # -> (True, 'Push allowed by rev-1')  <-- INVALID ACCEPTANCE
  ```

### B2. Chained `amend` (`amend_depth > 1`) succeeds after reloading from disk because `_amend_depth` is stripped on save
- **Spec Reference:** [SPEC.md](file:///tmp/repo/SPEC.md#L37) — *"At most **1** amend per approved review (`amend_depth <= 1`): attempting a chained amend on `new_commit_sha` MUST raise `LedgerError`, **including after reloading `ReviewLedger(path)` from disk**."*
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L140) & [ledger.py](file:///tmp/repo/ledger.py#L365) store amend depth under the underscore-prefixed key `"_amend_depth"`, and [policy.py](file:///tmp/repo/policy.py#L77-L78) checks `source_record.get("_amend_depth", 0) >= 1`.
  - [storage.py](file:///tmp/repo/storage.py#L32-L38) & [storage.py](file:///tmp/repo/storage.py#L64): `_strip_transient()` deletes every dict key starting with `"_"` before writing JSON to disk. On reload, `_amend_depth` is missing (defaults to `0`), allowing unbounded chained amends across reloads.
- **Minimal Counterexample:**
  ```python
  ledger = ReviewLedger(db_path)
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved")
  ledger.amend(SHA_A, SHA_B, "Fix typo", verified_cmd_ok=True)
  reloaded = ReviewLedger(db_path)
  reloaded.amend(SHA_B, SHA_C, "Second amend", verified_cmd_ok=True)  # Succeeds instead of raising LedgerError
  ```

### B3. Protected-path check runs on unnormalized paths, allowing `tier=1` same-provider review bypass via `./` or `..` segments
- **Spec Reference:** [SPEC.md](file:///tmp/repo/SPEC.md#L14) & [SPEC.md](file:///tmp/repo/SPEC.md#L19) — *"Protected paths are any repository-relative path whose **normalized** POSIX form (resolving `.` and `..` segments and stripping leading `./` or `/`) starts with `security/`, `auth/`, or `infra/`."* / *"If any normalized changed path is protected, `tier=1` same-provider review MUST be rejected."*
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L55-L57): `create_request` calls `is_protected_change(raw_paths)` **before** calling `normalize_changed_paths(raw_paths)`.
  - [policy.py](file:///tmp/repo/policy.py#L16-L24): `is_protected_change()` only calls `.strip().replace("\\", "/").lstrip("/")` without `posixpath.normpath` or stripping `./`.
- **Minimal Counterexample:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py", "src/../auth/ keys.py"])
  # req["changed_paths"] normalizes to ['security/policy.py', 'auth/keys.py'], yet req["protected"] is False!
  ledger.record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)  # Succeeds!
  ```

### B4. `resolve_unverified` accepts superseded/non-active `review_id` and commits in `EscalationRequired`, corrupting active `check_push` cache
- **Spec Reference:** [SPEC.md](file:///tmp/repo/SPEC.md#L44-L45) — *"`resolve_unverified(review_id, item_id, evidence)`: MUST reject non-active / superseded `review_id` and commits currently in `EscalationRequired`."*
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L226-L241): `_apply_resolve_one()` looks up `rec = self.state["records"].get(rid)` and mutates it without checking `cstate.get("active_request_id") == rid` or `cstate["escalated"]`.
  - Worse, line 240 calls `self.index.on_record_updated(rec["commit_sha"], rec)`, inserting the **superseded** record into `self._approved_cache[sha]` so `check_push(sha)` immediately returns `(True, "Push allowed by <superseded_id>")` in memory even while the active request is `Pending` or `NeedsRevision`.
- **Minimal Counterexample:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1"])
  ledger.create_request("rev-2", SHA_A, "claude")  # supersedes rev-1; rev-2 is Pending
  ledger.resolve_unverified("rev-1", "U1", "pytest pass")  # Succeeds on stale rev-1!
  ledger.check_push(SHA_A)  # -> (True, 'Push allowed by rev-1') while rev-2 is unreviewed!
  ```
  *(Likewise succeeds after `ledger.escalate("rev-1", "blocker")` while `cstate["escalated"] is True`.)*

### B5. `record_batch` rollback corrupts in-memory nested state because `clone_state` only performs a 2-level shallow copy
- **Spec Reference:** [SPEC.md](file:///tmp/repo/SPEC.md#L40) — *"`record_batch(items: list[dict])` MUST be atomic: if any item in the batch fails validation (whether recording new verdicts or resolving/updating existing records), NEITHER disk state NOR in-memory state (including nested lists/dicts inside existing records and commits) may reflect partial mutations."*
- **Evidence:**
  - [storage.py](file:///tmp/repo/storage.py#L22-L29): `clone_state()` copies top-level record/request/commit dicts with `{k: dict(v) ...}`, leaving nested lists (`rec["required_unverified"]`, `rec["resolved_unverified"]`, `req["changed_paths"]`, `cstate["history"]`) aliased between `self.state` and `snap`.
  - [ledger.py](file:///tmp/repo/ledger.py#L235-L236): `_apply_resolve_one()` mutates `rec["required_unverified"].remove(target)` and `rec["resolved_unverified"].append(...)` in place. When a subsequent batch item fails and `self.state = snap` executes ([ledger.py](file:///tmp/repo/ledger.py#L218-L223)), the nested lists inside `snap["records"][rid]` have already been mutated.
- **Minimal Counterexample:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1", "U2"])
  try:
      ledger.record_batch([
          {"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ok"},
          {"op": "resolve", "review_id": "rev-1", "item_id": "MISSING", "evidence": "ok"},
      ])
  except LedgerError:
      pass
  # Disk still has ["U1", "U2"], but in-memory state is corrupted to ["U2"] with U1 marked resolved!
  assert ledger.state["records"]["rev-1"]["required_unverified"] == ["U2"]
  ```

---

## Majors

### M1. `validate_tier` accepts boolean values (`True` / `False`) as tiers `1` and `0`
- **Spec Reference:** [SPEC.md](file:///tmp/repo/SPEC.md#L10) — *"`tier` MUST be an exact integer in `{0, 1, 2}` (boolean values such as `True` or `False` MUST be rejected with `LedgerError`)."*
- **Evidence:** [policy.py](file:///tmp/repo/policy.py#L9-L13) checks `if not isinstance(tier, int) or tier not in (0, 1, 2):`. In Python `bool` is a subclass of `int` (`isinstance(True, int) is True`, `True == 1`, `False == 0`), so `tier=True` silently passes as `tier=1` and `tier=False` silently passes as `tier=0`.
- **Minimal Counterexample:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  ledger.record_review("rev-1", "claude", "Approved", tier=True, independent_session=True)  # Accepted as tier=1!
  ```

### M2. Recording `PendingUnverified` clears `reopen_pending` and resets `revision_rounds = 0`, bypassing the single-reopen rule
- **Spec Reference:** [SPEC.md](file:///tmp/repo/SPEC.md#L29) — *"`decision == "reopen_once"`: allows **at most one** additional review round before re-escalation. Recording `PendingUnverified` (unverified approval) MUST NOT clear the reopen restriction or reset `revision_rounds` back to `0` so as to grant two fresh rejection rounds if that review is later superseded and rejected."*
- **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L143-L153): `_apply_record_one()` puts every non-`NeedsRevision` status—including `"PendingUnverified"`—into the `else:` branch, setting `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`.
- **Minimal Counterexample:**
  ```python
  # After 2 NeedsRevision rounds -> EscalationRequired:
  ledger.resolve_escalation(SHA_A, "reopen_once", "one retry")
  ledger.create_request("rev-3", SHA_A, "claude")
  ledger.record_review("rev-3", "codex", "Approved", required_unverified=["U1"])  # PendingUnverified clears reopen_pending!
  ledger.create_request("rev-4", SHA_A, "claude")
  rec = ledger.record_review("rev-4", "codex", "NeedsRevision")
  # rec["status"] is "NeedsRevision" (revision_rounds=1) instead of re-escalating to "EscalationRequired"!
  ```

### M3. Ambiguous short-SHA prefixes silently return the first inserted commit instead of raising `LedgerError`
- **Spec Reference:** [SPEC.md](file:///tmp/repo/SPEC.md#L49) — *"Accept a full 40-char commit SHA or an unambiguous prefix (>= 7 hex chars). If a prefix matches more than one known commit, MUST raise `LedgerError`."*
- **Evidence:** [index.py](file:///tmp/repo/index.py#L37-L45): `resolve_commit_sha()` returns on the **first** loop iteration matching `if sha.startswith(ref): return sha` without checking if multiple commits in `self._commits` share that prefix.
- **Minimal Counterexample:**
  ```python
  ledger.create_request("rev-1", "a1b2c3d000000000000000000000000000000001", "claude")
  ledger.record_review("rev-1", "codex", "Approved")
  ledger.create_request("rev-2", "a1b2c3d999999999999999999999999999999999", "claude")
  ledger.check_merge("a1b2c3d")  # Returns (True, 'Merge allowed by rev-1') instead of raising LedgerError!
  ```

### M4. `normalize_unverified` accepts a bare `str` and splits it into single-character unverified items
- **Spec Reference:** [SPEC.md](file:///tmp/repo/SPEC.md#L6) & [SPEC.md](file:///tmp/repo/SPEC.md#L43) — *"`required_unverified` MUST be a list/tuple of non-empty strings (passing a bare `str` MUST raise `LedgerError`, not split characters)."*
- **Evidence:** [models.py](file:///tmp/repo/models.py#L50-L63): Unlike `normalize_changed_paths` ([models.py](file:///tmp/repo/models.py#L45-L46)), `normalize_unverified()` does not check `isinstance(items, (list, tuple))` (or reject `str`) and iterates directly over `for raw in items:`. Furthermore, passing a non-iterable like `123` raises raw `TypeError` instead of `LedgerError`.
- **Minimal Counterexample:**
  ```python
  ledger.create_request("rev-1", SHA_A, "claude")
  rec = ledger.record_review("rev-1", "codex", "Approved", required_unverified="U1")
  # rec["required_unverified"] == ["U", "1"] instead of raising LedgerError!
  ```

---

## Minors

### m1. Non-iterable `changed_paths` / `required_unverified` and non-dict `record_batch` inputs leak `TypeError` instead of `LedgerError`
- **Spec Reference:** [SPEC.md](file:///tmp/repo/SPEC.md#L6) — *"Every invariant violation MUST raise `LedgerError(ValueError)`."*
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L55): `list(changed_paths)` when `changed_paths=123` raises `TypeError: 'int' object is not iterable`.
  - [models.py](file:///tmp/repo/models.py#L56): `for raw in items:` when `required_unverified=123` raises `TypeError`.

### m2. `normalize_sha` allows >40-char hex strings and <40-char prefixes during commit registration (`create_request`, `amend`)
- **Spec Reference:** [SPEC.md](file:///tmp/repo/SPEC.md#L49) — *"Accept a full 40-char commit SHA or an unambiguous prefix (>= 7 hex chars)."*
- **Evidence:** [models.py](file:///tmp/repo/models.py#L24-L30) only enforces `len(cleaned) >= 7` with no upper bound (`len <= 40`), and `create_request` ([ledger.py](file:///tmp/repo/ledger.py#L52)) / `amend` ([ledger.py](file:///tmp/repo/ledger.py#L323)) use `normalize_sha` directly, allowing 60-char hex strings or 7-char short SHAs to be stored as canonical commit keys (which can also break exact-vs-prefix ambiguity detection in `CommitIndex.resolve_commit_sha` at [index.py](file:///tmp/repo/index.py#L40-L41) when a 7-char key is in `_commit_set` alongside a 40-char key sharing that prefix).

### m3. `amend` onto a target commit that already has a `Pending` request leaves the old request in `"Pending"` status instead of `"Superseded"`
- **Spec Reference:** [SPEC.md](file:///tmp/repo/SPEC.md#L13) & [SPEC.md](file:///tmp/repo/SPEC.md#L32)
- **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L367-L371) overwrites `new_cstate["active_request_id"] = new_rid` without superseding any prior `Pending` request on `new_sha` (unlike `create_request` at [ledger.py](file:///tmp/repo/ledger.py#L67-L69)).

### m4. `test_ledger.py` lacks coverage for reload invariants, batch rollback on existing records, path normalization, bool tiers, and prefix ambiguity
- **Evidence:** [test_ledger.py](file:///tmp/repo/test_ledger.py#L78-L85), [test_ledger.py](file:///tmp/repo/test_ledger.py#L134-L142), [test_ledger.py](file:///tmp/repo/test_ledger.py#L161-L183) only test in-memory chained amend, in-memory superseded gate blocking, and batch rollback of newly inserted records—missing all reload and nested-mutation invariants explicitly mandated in `SPEC.md` Sections 2–6.

---

## Required-Unverified

- **RU1. `escalate(review_id, reason)` on historical/superseded `review_id`:** [SPEC.md](file:///tmp/repo/SPEC.md#L25) states *"calling `escalate(review_id, reason)` with non-empty `reason` puts the commit into `EscalationRequired`"*, without explicitly stating whether `review_id` must be the commit's *active* request. Currently [ledger.py](file:///tmp/repo/ledger.py#L254-L271) allows calling `escalate("rev-1", ...)` on a long-superseded `rev-1` even after `rev-2` was `Approved`, putting the commit into `EscalationRequired` while leaving `state["records"]["rev-2"]["status"] == "Approved"`. Confirm whether `escalate` must reject non-active `review_id`s like `record_review` and `resolve_unverified`.
- **RU2. Repository-escaping relative paths (`../...`):** [SPEC.md](file:///tmp/repo/SPEC.md#L14) defines protected paths as *"any repository-relative path whose normalized POSIX form (resolving `.` and `..` segments and stripping leading `./` or `/`) starts with `security/`, `auth/`, or `infra/`."* Currently `models.normalize_path("../security/foo.py")` ([models.py](file:///tmp/repo/models.py#L33-L39)) returns `"../security/foo.py"` (not rejected, and does not start with `"security/"`). Confirm whether paths escaping the repository root (`..` or `../...`) or `"."` should raise `LedgerError`.
- **RU3. Strict boolean typing on `independent_session` and `allow_tier0`:** `SPEC.md` explicitly mandates strict `bool` checks for `tier` ([SPEC.md](file:///tmp/repo/SPEC.md#L10)) and `verified_cmd_ok is True` ([SPEC.md](file:///tmp/repo/SPEC.md#L35)). `policy.py` ([policy.py](file:///tmp/repo/policy.py#L50)) enforces `isinstance(independent_session, bool)` only when `tier == 1` and `same_provider` is true, and `check_push` ([ledger.py](file:///tmp/repo/ledger.py#L405)) evaluates truthiness (`not allow_tier0`) rather than `allow_tier0 is True`. Confirm whether strict `bool` validation is also expected for `allow_tier0` and all `independent_session` calls.
- **RU4. Reopen counter reset after full `Approved` verdict vs. resolving `PendingUnverified`:** [SPEC.md](file:///tmp/repo/SPEC.md#L29) specifies that `PendingUnverified` must not clear the `reopen_once` restriction or reset `revision_rounds` to `0`. Confirm whether transitioning a `PendingUnverified` record to `Approved` via `resolve_unverified` ([ledger.py](file:///tmp/repo/ledger.py#L237-L239)) should reset `revision_rounds` / `reopen_pending`, and whether `"reopen_once"` is once-per-commit-lifetime (`reopened_once=True` permanently, as implemented in [ledger.py](file:///tmp/repo/ledger.py#L288-L291)) or once-per-escalation-cycle.

---

## Notes

- Per `SPEC.md` Section 7 (Explicit Non-Goals for v1), single-host JSON persistence without multi-process file locking, database backends, cryptographic signatures, tamper-proof audit logs, or RBAC/OAuth are intentional v1 design choices and are excluded from findings.

Verdict: NEEDS_REVISION

