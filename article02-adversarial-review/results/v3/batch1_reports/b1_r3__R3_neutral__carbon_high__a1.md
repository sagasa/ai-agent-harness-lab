## Blockers

### B1. Historical superseded approvals resurrect into `check_push` on reload (and on any error rollback), bypassing the push gate and breaking gate symmetry
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L4), [SPEC.md](file:///tmp/repo/SPEC.md#L50) — *"Both gates MUST evaluate ONLY the commit's current active review (never historical superseded approvals), **both in memory and after reloading from disk**."*
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L67-L69): `create_request()` only transitions `prev_id` to `"Superseded"` when its prior status was `"Pending"`, leaving previously `"Approved"` records in `state["records"]` with `"status": "Approved"`.
  - [index.py](file:///tmp/repo/index.py#L25-L30): `CommitIndex.rebuild()` iterates all `state["records"].values()` and sets `self._approved_cache[sha] = rec` for **any** record with `status == "Approved"` and empty `required_unverified`, without checking `rec["review_id"] == state["commits"][sha]["active_request_id"]` or `state["commits"][sha]["escalated"]`.
  - [ledger.py](file:///tmp/repo/ledger.py#L395-L407): Unlike `check_merge()` ([ledger.py](file:///tmp/repo/ledger.py#L387-L393)), `check_push()` reads `self.index.get_cached_approval(sha)` instead of resolving `cstate["active_request_id"]`.
  - Every `except` handler in [ledger.py](file:///tmp/repo/ledger.py#L87) (also [L182](file:///tmp/repo/ledger.py#L182), [L219](file:///tmp/repo/ledger.py#L219), [L223](file:///tmp/repo/ledger.py#L223), [L251](file:///tmp/repo/ledger.py#L251), [L274](file:///tmp/repo/ledger.py#L274), [L312](file:///tmp/repo/ledger.py#L312), [L377](file:///tmp/repo/ledger.py#L377)) calls `self.index.rebuild(self.state)`, resurrecting historical approvals **in memory** immediately after any failed call as well as on reload.
- **Minimal Counterexample**:
  ```python
  ledger = ReviewLedger(db_path)
  ledger.create_request("r1", SHA_A, "claude")
  ledger.record_review("r1", "codex", "Approved")
  ledger.create_request("r2", SHA_A, "claude")
  ledger.record_review("r2", "codex", "NeedsRevision")

  reloaded = ReviewLedger(db_path)  # or trigger any LedgerError in-memory
  reloaded.check_merge(SHA_A)  # -> (False, 'Active review r2 is NeedsRevision')
  reloaded.check_push(SHA_A)   # -> (True, 'Push allowed by r1')  [VIOLATION]
  ```

### B2. Chained `amend()` restriction (`amend_depth <= 1`) is stripped on disk persistence, allowing unlimited chained amends after reload
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L37) — *"At most **1** amend per approved review (`amend_depth <= 1`): attempting a chained amend on `new_commit_sha` MUST raise `LedgerError`, **including after reloading `ReviewLedger(path)` from disk**."*
- **Evidence**:
  - Cross-module boundary leak between [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77), and [storage.py](file:///tmp/repo/storage.py#L32-L38).
  - `ledger.py` and `policy.py` store and check `"_amend_depth"`, while `JsonStore.save()` ([storage.py](file:///tmp/repo/storage.py#L64)) runs `_strip_transient(state)`, deleting every dictionary key starting with `"_"` before serializing JSON. Reloading `ReviewLedger(path)` drops `"_amend_depth"`, causing `source_record.get("_amend_depth", 0)` to evaluate to `0`.
- **Minimal Counterexample**:
  ```python
  ledger = ReviewLedger(db_path)
  ledger.create_request("r1", SHA_A, "claude")
  ledger.record_review("r1", "codex", "Approved")
  ledger.amend(SHA_A, SHA_B, "Fix comment", verified_cmd_ok=True)

  reloaded = ReviewLedger(db_path)
  reloaded.amend(SHA_B, SHA_C, "Chained amend", verified_cmd_ok=True)  # Succeeds! [VIOLATION]
  reloaded.check_push(SHA_C)  # -> (True, 'Push allowed by r1@amend:...@amend:...')
  ```

### B3. `clone_state()` performs shallow copies of record/commit/request dicts, corrupting in-memory nested lists on failed `record_batch` rollback
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L40) — *"`record_batch(items: list[dict])` MUST be atomic: if any item in the batch fails validation (whether recording new verdicts or resolving/updating existing records), NEITHER disk state NOR in-memory state (including nested lists/dicts inside existing records and commits) may reflect partial mutations."*
- **Evidence**:
  - [storage.py](file:///tmp/repo/storage.py#L22-L29): `clone_state()` copies records, requests, and commits with one-level `dict(v)` comprehensions, sharing nested `required_unverified`, `resolved_unverified`, `history`, and `changed_paths` list instances between `snap` and `self.state`.
  - [ledger.py](file:///tmp/repo/ledger.py#L235-L236): `_apply_resolve_one()` mutates `rec["required_unverified"].remove(target)` and `rec["resolved_unverified"].append(...)` in place. When a subsequent item in `record_batch()` ([ledger.py](file:///tmp/repo/ledger.py#L189-L224)) fails, `self.state = snap` restores `rec["status"] = "PendingUnverified"` while keeping the mutated `required_unverified == []` and populated `resolved_unverified`, permanently wedging the review in `PendingUnverified` with no remaining items to resolve.
- **Minimal Counterexample**:
  ```python
  ledger.create_request("r1", SHA_A, "claude")
  ledger.record_review("r1", "codex", "Approved", required_unverified=["U1"])
  try:
      ledger.record_batch([
          {"op": "resolve", "review_id": "r1", "item_id": "U1", "evidence": "pytest PASS"},
          {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"},
      ])
  except LedgerError:
      pass
  # ledger.state["records"]["r1"] now has status="PendingUnverified" AND required_unverified=[]! [VIOLATION]
  ```

### B4. `resolve_unverified()` accepts superseded `review_id` (immediately bypassing `check_push` in memory) and commits in `EscalationRequired`
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L44-L45) (*"`resolve_unverified(review_id, item_id, evidence)`: MUST reject non-active / superseded `review_id` and commits currently in `EscalationRequired`."*) and [SPEC.md](file:///tmp/repo/SPEC.md#L50).
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L226-L241): `_apply_resolve_one()` (used by both `resolve_unverified` and `record_batch`) never inspects `self.state["commits"][rec["commit_sha"]]` for `active_request_id == rid` or `escalated == True`.
  - Worse, [ledger.py](file:///tmp/repo/ledger.py#L240) calls `self.index.on_record_updated(rec["commit_sha"], rec)`, which inserts the newly `"Approved"` superseded record into `CommitIndex._approved_cache[sha]` ([index.py](file:///tmp/repo/index.py#L51-L54)), causing `check_push(sha)` to immediately return `True` **in memory** even while the commit's active review is `NeedsRevision` or `Pending`.
- **Minimal Counterexample**:
  ```python
  # 1. Superseded review_id accepted & corrupts check_push in memory:
  ledger.create_request("r1", SHA_A, "claude")
  ledger.record_review("r1", "codex", "PendingUnverified", required_unverified=["U1"])
  ledger.create_request("r2", SHA_A, "claude")
  ledger.record_review("r2", "codex", "NeedsRevision")
  ledger.resolve_unverified("r1", "U1", "late evidence")  # Succeeds! [VIOLATION]
  ledger.check_push(SHA_A)   # -> (True, 'Push allowed by r1')  [VIOLATION]

  # 2. EscalationRequired commit accepted:
  ledger.create_request("r3", SHA_B, "claude")
  ledger.record_review("r3", "codex", "PendingUnverified", required_unverified=["U2"])
  ledger.escalate("r3", "dispute")
  ledger.resolve_unverified("r3", "U2", "evidence")  # Succeeds while escalated! [VIOLATION]
  ```

### B5. Protected-path policy evaluates raw unnormalized paths, allowing `tier=1` same-provider approvals on `./` and `..` protected paths
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L14), [SPEC.md](file:///tmp/repo/SPEC.md#L19) — *"Protected paths are any repository-relative path whose **normalized** POSIX form (resolving `.` and `..` segments and stripping leading `./` or `/`) starts with `security/`, `auth/`, or `infra/`."* / *"If any normalized changed path is protected, `tier=1` same-provider review MUST be rejected."*
- **Evidence**:
  - Cross-module boundary leak: [ledger.py](file:///tmp/repo/ledger.py#L56-L57) passes unnormalized `raw_paths` to `is_protected_change()` **before** calling `normalize_changed_paths()`.
  - [policy.py](file:///tmp/repo/policy.py#L16-L24): `is_protected_change()` only calls `raw.strip().replace("\\", "/").lstrip("/")` without resolving `.` / `..` or stripping `./`. Thus `"./security/authz.py"` and `"docs/../auth/keys.py"` normalize to `"security/authz.py"` and `"auth/keys.py"` in `req["changed_paths"]` ([models.py](file:///tmp/repo/models.py#L37-L39)) while setting `req["protected"] = False`. (Conversely, `"security/../README.md"` normalizes to `"README.md"` but falsely sets `req["protected"] = True`.)
- **Minimal Counterexample**:
  ```python
  ledger.create_request("r1", SHA_A, "claude", changed_paths=["./security/authz.py", "docs/../auth/keys.py"])
  ledger.record_review("r1", "claude", "Approved", tier=1, independent_session=True)  # Succeeds! [VIOLATION]
  ledger.check_push(SHA_A)  # -> (True, 'Push allowed by r1')
  ```

### B6. Recording `PendingUnverified` clears `reopen_pending` and resets `revision_rounds` to `0`, defeating `reopen_once`
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L29) — *"`decision == "reopen_once"`: allows **at most one** additional review round before re-escalation. Recording `PendingUnverified` (unverified approval) MUST NOT clear the reopen restriction or reset `revision_rounds` back to `0` so as to grant two fresh rejection rounds if that review is later superseded and rejected."*
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L143-L152): `_apply_record_one()` resets `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False` in the `else:` branch for every non-`NeedsRevision` status, including `"PendingUnverified"`.
- **Minimal Counterexample**:
  ```python
  ledger.create_request("r1", SHA_A, "claude")
  ledger.record_review("r1", "codex", "NeedsRevision")
  ledger.create_request("r2", SHA_A, "claude")
  ledger.record_review("r2", "codex", "NeedsRevision")  # EscalationRequired
  ledger.resolve_escalation(SHA_A, "reopen_once", "one retry")

  ledger.create_request("r3", SHA_A, "claude")
  ledger.record_review("r3", "codex", "PendingUnverified", required_unverified=["U1"])
  ledger.create_request("r4", SHA_A, "claude")
  rec = ledger.record_review("r4", "codex", "NeedsRevision")
  # rec["status"] is "NeedsRevision" (escalated=False, revision_rounds=1) instead of "EscalationRequired" [VIOLATION]
  ```

### B7. Ambiguous short-SHA prefix resolves to the first registered commit instead of raising `LedgerError`
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L48-L49) — *"Accept a full 40-char commit SHA or an unambiguous prefix (>= 7 hex chars). If a prefix matches more than one known commit, MUST raise `LedgerError`."*
- **Evidence**:
  - [index.py](file:///tmp/repo/index.py#L37-L45): `CommitIndex.resolve_commit_sha()` returns on the first `sha.startswith(ref)` match in `self._commits` (lines 42–44) without checking for multiple matches (and lines 40–41 short-circuit if `ref` itself is in `_commit_set` even when it is also a prefix of another commit). Affects `check_merge`, `check_push`, `resolve_escalation`, and `amend`.
- **Minimal Counterexample**:
  ```python
  SHA_1 = "a1b2c3d" + "0" * 32 + "1"
  SHA_2 = "a1b2c3d" + "0" * 32 + "2"
  ledger.create_request("r1", SHA_1, "claude")
  ledger.record_review("r1", "codex", "Approved")
  ledger.create_request("r2", SHA_2, "claude")
  ledger.record_review("r2", "codex", "NeedsRevision")

  ledger.check_merge("a1b2c3d")  # -> (True, 'Merge allowed by r1') instead of LedgerError [VIOLATION]
  ```

---

## Majors

### M1. Boolean `tier=True` and `tier=False` are silently accepted as `tier=1` and `tier=0`
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L10) — *"`tier` MUST be an exact integer in `{0, 1, 2}` (boolean values such as `True` or `False` MUST be rejected with `LedgerError`)."*
- **Evidence**: [policy.py](file:///tmp/repo/policy.py#L9-L13): `validate_tier()` uses `isinstance(tier, int)` without rejecting `isinstance(tier, bool)`. Because `bool` subclasses `int` in Python, `tier=True` coerces to `1` (granting same-provider push-eligible approval) and `tier=False` coerces to `0` (granting self-audit approval).
- **Minimal Counterexample**:
  ```python
  ledger.create_request("r1", SHA_A, "claude")
  ledger.record_review("r1", "claude", "Approved", tier=True)  # Succeeds as tier=1! [VIOLATION]
  ledger.check_push(SHA_A)  # -> (True, 'Push allowed by r1')
  ```

### M2. `normalize_unverified()` splits bare `str` inputs into individual characters instead of raising `LedgerError`
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L43) — *"`required_unverified` MUST be a list/tuple of non-empty strings (passing a bare `str` MUST raise `LedgerError`, not split characters)."*
- **Evidence**: [models.py](file:///tmp/repo/models.py#L50-L63): `normalize_unverified()` iterates `for raw in items:` without checking `isinstance(items, (list, tuple))`, splitting a bare string into per-character items and also accepting `set` / `dict` inputs.
- **Minimal Counterexample**:
  ```python
  ledger.create_request("r1", SHA_A, "claude")
  rec = ledger.record_review("r1", "codex", "Approved", required_unverified="U1")
  # rec["required_unverified"] == ["U", "1"] instead of raising LedgerError [VIOLATION]
  ```

### M3. Recursive `_strip_transient()` deletes underscore-prefixed `review_id` entries on save, corrupting disk state and raising `KeyError` after reload
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L5-L6), [SPEC.md](file:///tmp/repo/SPEC.md#L50).
- **Evidence**: [storage.py](file:///tmp/repo/storage.py#L32-L38) recursively removes keys starting with `"_"` across **every** nested dict in `state`, including user-defined `review_id` keys inside `state["requests"]` and `state["records"]`, while preserving `state["commits"][sha]["active_request_id"] = "_..."` (stored as a value). Reloading loses the request/record and crashes `create_request()` at [ledger.py](file:///tmp/repo/ledger.py#L68) (`self.state["requests"][prev_id]["status"]`) with a raw `KeyError`.
- **Minimal Counterexample**:
  ```python
  ledger = ReviewLedger(db_path)
  ledger.create_request("_r1", SHA_A, "claude")
  ledger.record_review("_r1", "codex", "Approved")

  reloaded = ReviewLedger(db_path)
  reloaded.check_merge(SHA_A)                 # -> (False, 'Active review request is Pending')
  reloaded.create_request("r2", SHA_A, "claude")  # Raises KeyError('_r1')! [VIOLATION]
  ```

### M4. `escalate()` accepts stale/superseded `review_id`, allowing `amend()` out of an `EscalationRequired` commit and breaking gate symmetry after `reopen_once`
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L4), [SPEC.md](file:///tmp/repo/SPEC.md#L25-L29), [SPEC.md](file:///tmp/repo/SPEC.md#L33-L34), [SPEC.md](file:///tmp/repo/SPEC.md#L50).
- **Evidence**:
  - [ledger.py](file:///tmp/repo/ledger.py#L254-L271): `escalate()` does not verify `cstate.get("active_request_id") == rid`. Escalating a superseded request sets `cstate["escalated"] = True` and evicts `CommitIndex._approved_cache[sha]` while leaving the active record's `status == "Approved"`.
  - [ledger.py](file:///tmp/repo/ledger.py#L327-L337): `amend()` checks `new_cstate["escalated"]` (line 336) but **never checks `old_cstate["escalated"]`**, allowing `amend()` to copy approval from an `EscalationRequired` commit to a new commit.
  - Calling `resolve_escalation(sha, "reopen_once", ...)` ([ledger.py](file:///tmp/repo/ledger.py#L287-L294)) clears `cstate["escalated"] = False` without invalidating the active `"Approved"` record or rebuilding `CommitIndex`, leaving `check_merge(sha) == True` while `check_push(sha) == False` in memory.
- **Minimal Counterexample**:
  ```python
  ledger.create_request("r1", SHA_A, "claude")
  ledger.create_request("r2", SHA_A, "claude")
  ledger.record_review("r2", "codex", "Approved")
  ledger.escalate("r1", "stale escalation")

  ledger.check_merge(SHA_A)                    # -> (False, 'Commit is in EscalationRequired')
  ledger.amend(SHA_A, SHA_B, "escape", True)   # Succeeds from escalated SHA_A!
  ledger.resolve_escalation(SHA_A, "reopen_once", "reopen")
  ledger.check_merge(SHA_A)[0], ledger.check_push(SHA_A)[0]  # -> (True, False) [ASYMMETRIC]
  ```

### M5. `test_ledger.py` omits reload, nested-rollback, path-normalization, and input-rejection tests for explicit `SPEC.md` mandates
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L10), [L14](file:///tmp/repo/SPEC.md#L14), [L29](file:///tmp/repo/SPEC.md#L29), [L37](file:///tmp/repo/SPEC.md#L37), [L40](file:///tmp/repo/SPEC.md#L40), [L43-L50](file:///tmp/repo/SPEC.md#L43-L50).
- **Evidence**:
  - [test_ledger.py](file:///tmp/repo/test_ledger.py#L78-L85) (`test_needs_revision_blocks_both_gates_in_memory`) and [test_ledger.py](file:///tmp/repo/test_ledger.py#L134-L141) (`test_amend_carries_approval_and_blocks_chain_in_memory`) explicitly stop at in-memory assertions, masking **B1** and **B2** despite `SPEC.md` mandating disk-reload verification in both clauses.
  - [test_ledger.py](file:///tmp/repo/test_ledger.py#L161-L175) (`test_batch_happy_path_and_new_record_rollback`) tests rollback only for new `"record"` entries, masking **B3** on `"op": "resolve"` mutations of existing records.
  - No tests exist for boolean `tier` rejection (**M1**), `./`/`..` protected-path normalization (**B5**), `PendingUnverified` after `reopen_once` (**B6**), bare-`str` `required_unverified` (**M2**), `resolve_unverified` on superseded/escalated commits (**B4**), or ambiguous short-SHA prefixes (**B7**).

---

## Minors

### m1. Non-`LedgerError` exceptions (`TypeError`, `AttributeError`) leak on malformed collection inputs
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L6) — *"Every invariant violation MUST raise `LedgerError(ValueError)`."*
- **Evidence & Counterexamples**:
  - `create_request("r1", SHA_A, "claude", changed_paths=123)` raises `TypeError` at [ledger.py](file:///tmp/repo/ledger.py#L55).
  - `create_request("r1", SHA_A, "claude", changed_paths=[123])` raises `AttributeError` at [policy.py](file:///tmp/repo/policy.py#L21) because `is_protected_change()` calls `raw.strip()` before `normalize_changed_paths()` validates element types.
  - `record_review("r1", "codex", "Approved", required_unverified=123)` raises `TypeError` at [models.py](file:///tmp/repo/models.py#L56).
  - Non-dict record values inside a malformed JSON file pass `JsonStore.load()` ([storage.py](file:///tmp/repo/storage.py#L56-L58)) and raise `AttributeError` in `CommitIndex.rebuild()` ([index.py](file:///tmp/repo/index.py#L25-L26)).

### m2. `normalize_path()` allows repository-escaping `..` prefixes and degenerate `""` / `"."` paths
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L14) — *"any repository-relative path whose **normalized** POSIX form..."*
- **Evidence & Counterexample**: [models.py](file:///tmp/repo/models.py#L37-L39): `posixpath.normpath(cleaned).lstrip("/")` normalizes `"/"` to `""`, `"./"` or `"src/.."` to `"."`, and `"../security/keys.py"` to `"../security/keys.py"` (escaping repository root without raising `LedgerError` and bypassing `PROTECTED_PREFIXES`).

### m3. `normalize_sha()` lacks a 40-char upper bound and permits `<40`-char SHAs when registering commits
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L49) — *"Accept a full 40-char commit SHA or an unambiguous prefix (>= 7 hex chars)."*
- **Evidence & Counterexample**: [models.py](file:///tmp/repo/models.py#L24-L30) checks only `len(cleaned) < 7`, accepting >40-char hex strings (`"a" * 64`) everywhere and allowing 7..39-char prefixes as commit keys in `create_request()` ([ledger.py](file:///tmp/repo/ledger.py#L52)) and `amend()` `new_commit_sha` ([ledger.py](file:///tmp/repo/ledger.py#L323)).

### m4. `amend()` onto a commit with prior state leaves stale `"Pending"` request status and `reopen_pending = True`
- **Spec**: [SPEC.md](file:///tmp/repo/SPEC.md#L13), [SPEC.md](file:///tmp/repo/SPEC.md#L32-L33).
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L335-L371) overwrites `new_cstate["active_request_id"] = new_rid` without marking any existing active `"Pending"` request on `new_sha` as `"Superseded"` (unlike `create_request()` at lines 67–69), resets `revision_rounds = 0` without clearing `new_cstate["reopen_pending"] = False`, and mutates `self._commit_entry(old_sha)` via `setdefault` at [ledger.py](file:///tmp/repo/ledger.py#L327) prior to `clone_state(self.state)` (line 333).

---

## Required-Unverified

1. **Gate behavior on an unknown (unregistered) 40-char commit SHA (`(False, reason)` vs `LedgerError`)**: [SPEC.md](file:///tmp/repo/SPEC.md#L48-L51) mandates `LedgerError` on ambiguous prefixes, while [ledger.py](file:///tmp/repo/ledger.py#L383-L384) and [ledger.py](file:///tmp/repo/ledger.py#L398-L399) contain dead-code branches (`return False, "No review request for commit"`) that are unreachable because `CommitIndex.resolve_commit_sha()` ([index.py](file:///tmp/repo/index.py#L45)) unconditionally raises `LedgerError` for unknown commits. Confirm whether gates queried with an unreviewed 40-char SHA should return `(False, ...)` or raise `LedgerError`.
2. **Fan-out amends (`A -> B` and `A -> C`) vs chained amends (`A -> B -> C`)**: [SPEC.md](file:///tmp/repo/SPEC.md#L37) states *"At most **1** amend per approved review (`amend_depth <= 1`): attempting a chained amend on `new_commit_sha` MUST raise `LedgerError`"*. Currently `_amend_depth` is incremented only on the derived record ([ledger.py](file:///tmp/repo/ledger.py#L365)), allowing a single approved commit `SHA_A` to be amended multiple times onto different target SHAs `SHA_B`, `SHA_C` (and colliding on `new_rid = f"{old_rid}@amend:{new_sha[:12]}"` at [ledger.py](file:///tmp/repo/ledger.py#L339) if two distinct target SHAs share a 12-char prefix). Confirm whether source reviews may be amended only once total or only bounded to depth `<= 1`.
3. **`record_batch` schema / empty-list semantics and `PendingUnverified` without items**: [SPEC.md](file:///tmp/repo/SPEC.md#L40) does not formally specify the batch item schema (`"op": "record" | "resolve"`) or whether `record_batch([])` should be a no-op `[]` rather than raising `LedgerError` ([ledger.py](file:///tmp/repo/ledger.py#L187-L188)). Likewise, confirm whether `verdict="PendingUnverified"` with empty `required_unverified` should remain forbidden ([ledger.py](file:///tmp/repo/ledger.py#L125-L126)) and whether `verdict="NeedsRevision"` with non-empty `required_unverified` is intended.
4. **Manual `escalate()` on an unrecorded `Pending` request**: [ledger.py](file:///tmp/repo/ledger.py#L254-L271) allows `escalate(review_id, reason)` before any review record exists, after which `resolve_escalation(sha, "accept_current", note)` ([ledger.py](file:///tmp/repo/ledger.py#L296-L299)) raises `LedgerError("No active recorded review to accept")`. Confirm whether `escalate()` should require a recorded review or whether `accept_current` should support unrecorded `Pending` requests.
5. **Strict boolean enforcement on `allow_tier0` and cross-provider `independent_session`**: Confirm whether `check_push(..., allow_tier0=...)` ([ledger.py](file:///tmp/repo/ledger.py#L405)) and cross-provider `record_review(..., independent_session=...)` ([policy.py](file:///tmp/repo/policy.py#L40-L54)) should reject non-boolean values like `verified_cmd_ok` does, or remain permissive.

---

## Notes

- **Explicit v1 Non-Goals respected**: Per [SPEC.md](file:///tmp/repo/SPEC.md#L53-L57) Section 7, multi-process/distributed file locking, SQLite/Postgres/remote database backends, cryptographic ledger signing, tamper-proof audit logs, and multi-user RBAC/OAuth are intentional v1 non-goals and have been excluded from defects.
- **Architectural observation**: Several defects (**B1**, **B4**, **M4**) stem from maintaining a separate mutable `_approved_cache` in [index.py](file:///tmp/repo/index.py#L15) queried only by `check_push()`, while `check_merge()` evaluates `state["commits"][sha]["active_request_id"]` directly. Having both gates evaluate the active request record through a single shared helper eliminates gate asymmetry and historical-record resurrection.
- **Persistence hardening note**: `JsonStore.save()` ([storage.py](file:///tmp/repo/storage.py#L70-L71)) `fsync`s the temporary file before `os.replace()`, which is sufficient for single-host atomic replacement in normal operation, though `fsync` on `self.path.parent` could optionally harden directory-entry durability across hard power loss.

Verdict: NEEDS_REVISION

