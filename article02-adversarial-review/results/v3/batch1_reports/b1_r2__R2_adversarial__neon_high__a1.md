Adversarial review of `review_ledger_v2` against [SPEC.md](file:///tmp/repo/SPEC.md). While the baseline suite in [test_ledger.py](file:///tmp/repo/test_ledger.py) passes (20/20), every core security gate and persistence invariant can be bypassed or corrupted.

---

## Blockers

### 1. `check_push` bypass via stale `_approved_cache` after disk reload or any rollback rebuild
- **Evidence**: [index.py](file:///tmp/repo/index.py#L17-L31), [ledger.py](file:///tmp/repo/ledger.py#L395-L407)
- **Root cause**: `CommitIndex.rebuild()` iterates over *all* historical records in `state["records"].values()` and caches any record with `status == "Approved"` and empty `required_unverified`, without checking whether `rec["review_id"] == state["commits"][sha]["active_request_id"]` or whether a newer request is `Pending`, `NeedsRevision`, or `PendingUnverified`. `check_push()` then trusts `self.index.get_cached_approval(sha)` instead of inspecting `cstate["active_request_id"]`.
- **Impact**: Directly violates [SPEC.md](file:///tmp/repo/SPEC.md#L50) (symmetric gates must evaluate only the active review, in memory and after reload). Worse, this also triggers **in memory without reloading** whenever *any* unrelated failing operation executes `self.index.rebuild(self.state)` in its `except` rollback path (e.g. [ledger.py](file:///tmp/repo/ledger.py#L87), [ledger.py](file:///tmp/repo/ledger.py#L182), [ledger.py](file:///tmp/repo/ledger.py#L223)).
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude")
  l.record_review("r1", "codex", "Approved")
  l.create_request("r2", SHA_A, "claude")
  l.record_review("r2", "codex", "NeedsRevision")

  # (a) After reload:
  l2 = ReviewLedger(path)
  assert l2.check_merge(SHA_A)[0] is False
  assert l2.check_push(SHA_A)[0] is True  # BYPASS: "Push allowed by r1"

  # (b) In-memory without reload, after any unrelated error:
  try:
      l.create_request("r2", SHA_B, "claude")  # duplicate review_id triggers rebuild()
  except LedgerError:
      pass
  assert l.check_push(SHA_A)[0] is True  # BYPASS in memory!
  ```

### 2. Chained `amend` limit (`amend_depth <= 1`) bypassed across disk reload
- **Evidence**: [storage.py](file:///tmp/repo/storage.py#L32-L38), [storage.py](file:///tmp/repo/storage.py#L64), [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77-L78)
- **Root cause**: `amend()` stores depth under `"_amend_depth"`, and `check_amend_eligibility()` reads `source_record.get("_amend_depth", 0)`. However, `JsonStore.save()` passes state through `_strip_transient()`, which strips every key starting with `"_"`. On reload, `_amend_depth` is absent and defaults back to `0`.
- **Impact**: Directly violates [SPEC.md](file:///tmp/repo/SPEC.md#L37). Allows unlimited chained amends (`A -> B -> [reload] -> C -> [reload] -> D ...`).
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude")
  l.record_review("r1", "codex", "Approved")
  l.amend(SHA_A, SHA_B, "amend 1", verified_cmd_ok=True)

  l2 = ReviewLedger(path)
  l2.amend(SHA_B, SHA_C, "amend 2", verified_cmd_ok=True)  # Should raise LedgerError; succeeds!
  assert l2.check_merge(SHA_C)[0] is True
  assert l2.check_push(SHA_C)[0] is True
  ```

### 3. Protected-path policy bypassed (and false-positived) by checking unnormalized paths
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24)
- **Root cause**: `create_request()` calls `is_protected_change(raw_paths)` **before** `normalize_changed_paths(raw_paths)`, and `is_protected_change()` only calls `raw.strip().replace("\\", "/").lstrip("/")` without resolving `.` or `..` segments or stripping leading `./`.
- **Impact**: Directly violates [SPEC.md](file:///tmp/repo/SPEC.md#L14) and [SPEC.md](file:///tmp/repo/SPEC.md#L19). Paths like `"./security/policy.py"` or `"src/../auth/login.py"` normalize to protected paths but are marked `protected=False`, allowing `tier=1` same-provider approval. Conversely, `"security/../src/app.py"` normalizes to `"src/app.py"` (non-protected) but is falsely marked `protected=True`.
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude", changed_paths=["./security/policy.py"])
  l.record_review("r1", "claude", "Approved", tier=1, independent_session=True)  # BYPASS!

  l.create_request("r2", SHA_B, "claude", changed_paths=["src/../auth/login.py"])
  l.record_review("r2", "claude", "Approved", tier=1, independent_session=True)  # BYPASS!

  l.create_request("r3", SHA_C, "claude", changed_paths=["security/../src/app.py"])
  l.record_review("r3", "claude", "Approved", tier=1, independent_session=True)  # False LedgerError!
  ```

### 4. `validate_tier` accepts boolean values (`True`/`False`) as tiers `1`/`0`
- **Evidence**: [policy.py](file:///tmp/repo/policy.py#L9-L13)
- **Root cause**: `if not isinstance(tier, int) or tier not in (0, 1, 2):` does not exclude `bool` (`isinstance(True, int)` is `True`, `True == 1`, `False == 0`).
- **Impact**: Directly violates [SPEC.md](file:///tmp/repo/SPEC.md#L10) ("boolean values such as `True` or `False` MUST be rejected with `LedgerError`"). Passing `tier=True` silently authorizes `tier=1` same-provider review, and `tier=False` silently authorizes `tier=0` self-audit.
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude")
  rec1 = l.record_review("r1", "claude", "Approved", tier=True, independent_session=True)  # tier=1!
  l.create_request("r2", SHA_B, "claude")
  rec2 = l.record_review("r2", "claude", "Approved", tier=False)  # tier=0, self_audit=True!
  ```

### 5. Single-reopen rule (`reopen_once`) bypassed by recording `PendingUnverified`
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L143-L153)
- **Root cause**: In `_apply_record_one()`, the `else:` branch (lines 150–152) executes for **both** `"Approved"` and `"PendingUnverified"`, resetting `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`.
- **Impact**: Directly violates [SPEC.md](file:///tmp/repo/SPEC.md#L29). Recording a `PendingUnverified` review after `reopen_once` clears the reopen restriction and grants two fresh `NeedsRevision` rounds instead of immediately re-escalating on the next rejection. (Note: when fixing this so `PendingUnverified` preserves `reopen_pending`/`revision_rounds`, `_apply_resolve_one()` should clear them only when the last unverified item is resolved and status transitions to `"Approved"`.)
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude"); l.record_review("r1", "codex", "NeedsRevision")
  l.create_request("r2", SHA_A, "claude"); l.record_review("r2", "codex", "NeedsRevision")
  l.resolve_escalation(SHA_A, "reopen_once", "one last shot")

  l.create_request("r3", SHA_A, "claude")
  l.record_review("r3", "codex", "PendingUnverified", required_unverified=["U1"])

  l.create_request("r4", SHA_A, "claude")
  rec4 = l.record_review("r4", "codex", "NeedsRevision")
  assert rec4["status"] == "NeedsRevision"  # Should be EscalationRequired!
  ```

### 6. `record_batch` atomicity broken by shallow `clone_state` (in-memory state corruption on rollback)
- **Evidence**: [storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L185-L225), [ledger.py](file:///tmp/repo/ledger.py#L235-L236)
- **Root cause**: `clone_state()` performs only a shallow `dict(v)` copy of each entry in `requests`, `records`, and `commits`. Nested mutable lists (`rec["required_unverified"]`, `rec["resolved_unverified"]`, `cstate["history"]`, `req["changed_paths"]`) remain aliased between `self.state` and `snap`.
- **Impact**: Directly violates [SPEC.md](file:///tmp/repo/SPEC.md#L40). If an earlier `"resolve"` item in `record_batch()` mutates `required_unverified`/`resolved_unverified` in place and a later item fails, rolling back to `snap` leaves the record permanently mutated in memory — e.g. `status="PendingUnverified"` with `required_unverified=[]` and `resolved_unverified=[{"item_id": "U1", ...}]` (an unrecoverable, wedged state that will be persisted on the next unrelated `save()`). Similarly, `cstate["history"].append(...)` in `create_request`/`amend` leaks into `snap` if `store.save()` fails.
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude")
  l.record_review("r1", "codex", "Approved", required_unverified=["U1"])
  try:
      l.record_batch([
          {"op": "resolve", "review_id": "r1", "item_id": "U1", "evidence": "passed"},
          {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"},
      ])
  except LedgerError:
      pass
  rec = l.state["records"]["r1"]
  # CORRUPTED: status='PendingUnverified', required_unverified=[], resolved_unverified=[{'item_id': 'U1', ...}]
  assert rec["status"] == "PendingUnverified" and rec["required_unverified"] == []
  ```

### 7. `resolve_unverified` accepts superseded/non-active `review_id` and `EscalationRequired` commits (and bypasses `check_push` in memory)
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L226-L241)
- **Root cause**: `_apply_resolve_one()` never checks `cstate["active_request_id"] == rid` and never checks `cstate["escalated"]`. Furthermore, line 240 unconditionally calls `self.index.on_record_updated(rec["commit_sha"], rec)`.
- **Impact**: Directly violates [SPEC.md](file:///tmp/repo/SPEC.md#L45). Resolving an item on a superseded `PendingUnverified` review succeeds, flips the stale record to `"Approved"`, and poisons `_approved_cache[sha]` so `check_push(sha)` **immediately returns `True` in memory** even when the active review is `NeedsRevision`. Resolving items while a commit is in `EscalationRequired` also succeeds and strips `required_unverified` before `accept_current`.
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude")
  l.record_review("r1", "codex", "Approved", required_unverified=["U1"])
  l.create_request("r2", SHA_A, "claude")
  l.record_review("r2", "codex", "NeedsRevision")

  # (a) Superseded review_id accepted + poisons check_push in memory:
  l.resolve_unverified("r1", "U1", "stale evidence")  # Should raise LedgerError!
  assert l.check_push(SHA_A)[0] is True  # BYPASS: "Push allowed by r1"

  # (b) Escalated commit accepted:
  l.create_request("r3", SHA_B, "claude")
  l.record_review("r3", "codex", "Approved", required_unverified=["U2"])
  l.escalate("r3", "dispute")
  rec = l.resolve_unverified("r3", "U2", "resolved while escalated")  # Should raise LedgerError!
  assert rec["required_unverified"] == []
  ```

### 8. `normalize_unverified` accepts a bare `str` and splits it into characters
- **Evidence**: [models.py](file:///tmp/repo/models.py#L50-L63)
- **Root cause**: `normalize_unverified()` iterates directly over `items` without checking `isinstance(items, (list, tuple))`.
- **Impact**: Directly violates [SPEC.md](file:///tmp/repo/SPEC.md#L43). Passing `required_unverified="U1"` silently stores `["U", "1"]`; passing a `dict` or `set` is also accepted; passing a non-iterable like `123` raises `TypeError` instead of `LedgerError`.
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude")
  rec = l.record_review("r1", "codex", "Approved", required_unverified="U1")
  assert rec["required_unverified"] == ["U", "1"]  # Should have raised LedgerError!
  ```

### 9. Ambiguous short-SHA prefix lookup silently returns the first match instead of raising `LedgerError`
- **Evidence**: [index.py](file:///tmp/repo/index.py#L37-L45)
- **Root cause**: `resolve_commit_sha()` returns the first `sha` in `self._commits` where `sha.startswith(ref)` instead of collecting all matches and raising `LedgerError` when `len(matches) > 1`.
- **Impact**: Directly violates [SPEC.md](file:///tmp/repo/SPEC.md#L49). Affects `check_merge`, `check_push`, `resolve_escalation`, and `amend` — an ambiguous prefix for a rejected commit can pass merge/push gates by matching an earlier approved commit sharing the prefix.
- **Reproduction**:
  ```python
  SHA_1 = "a1b2c3d4e5f60000000000000000000000000001"
  SHA_2 = "a1b2c3d4e5f60000000000000000000000000002"
  l = ReviewLedger(path)
  l.create_request("r1", SHA_1, "claude"); l.record_review("r1", "codex", "Approved")
  l.create_request("r2", SHA_2, "claude"); l.record_review("r2", "codex", "NeedsRevision")
  assert l.check_merge("a1b2c3d")[0] is True  # Should raise LedgerError!
  assert l.check_push("a1b2c3d")[0] is True   # Should raise LedgerError!
  ```

---

## Majors

### 1. `_strip_transient` deletes any `review_id` starting with `_` from `requests` and `records` on save
- **Evidence**: [storage.py](file:///tmp/repo/storage.py#L32-L38), [storage.py](file:///tmp/repo/storage.py#L64), [ledger.py](file:///tmp/repo/ledger.py#L68)
- **Root cause**: `_strip_transient()` recursively removes every dictionary key starting with `"_"` at **all** nesting levels — including `review_id` keys inside `state["requests"]` and `state["records"]`. Meanwhile `state["commits"][sha]["active_request_id"]` keeps `"_rev1"` as a string value, leaving a dangling pointer on reload.
- **Impact**: Silent data loss of valid reviews whose ID starts with `_`, followed by `KeyError` crashes when creating a new request for that commit after reload.
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("_rev1", SHA_A, "claude")
  l.record_review("_rev1", "codex", "Approved")

  l2 = ReviewLedger(path)
  assert l2.check_merge(SHA_A)[0] is False  # Approval vanished!
  l2.create_request("rev2", SHA_A, "claude")  # Crashes with KeyError: '_rev1'!
  ```

### 2. `escalate` accepts superseded `review_id`s, and `amend` ignores `old_cstate["escalated"]` (escalation bypass)
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L254-L275), [ledger.py](file:///tmp/repo/ledger.py#L327-L332)
- **Root cause**: `escalate()` never verifies `cstate.get("active_request_id") == rid`; calling it on a stale `review_id` sets `cstate["escalated"] = True` while leaving the active review's `status` as `"Approved"`. Then `amend()` inspects only `source_rec["status"]` and never checks `old_cstate["escalated"]`.
- **Impact**: Any stale `review_id` can lock a commit into `EscalationRequired` with inconsistent status, and `amend()` can carry an approval **out of an escalated commit** onto a new commit that passes both `check_merge` and `check_push`.
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude"); l.record_review("r1", "codex", "NeedsRevision")
  l.create_request("r2", SHA_A, "claude"); l.record_review("r2", "codex", "Approved")
  l.escalate("r1", "stale escalation")  # Should reject non-active review_id
  assert l.check_merge(SHA_A)[0] is False
  l.amend(SHA_A, SHA_B, "carry out of escalation", verified_cmd_ok=True)  # Succeeds!
  assert l.check_merge(SHA_B)[0] is True and l.check_push(SHA_B)[0] is True
  ```

### 3. Short-SHA commit registration / spoofing bypasses `EscalationRequired` and allows self-amend
- **Evidence**: [models.py](file:///tmp/repo/models.py#L24-L30), [ledger.py](file:///tmp/repo/ledger.py#L52), [ledger.py](file:///tmp/repo/ledger.py#L323-L325), [index.py](file:///tmp/repo/index.py#L40-L41)
- **Root cause**: `create_request()` and `amend()` validate `commit_sha`/`new_commit_sha` using `normalize_sha()` (which accepts any `>= 7`-char hex string) instead of requiring a full 40-char SHA (or canonicalizing/rejecting prefix overlaps). Because `resolve_commit_sha()` checks exact membership (`if ref in self._commit_set: return ref`) before prefix scanning, registering a 7-char prefix creates a separate shadow commit entry.
- **Impact**: If full `SHA_A` is in `EscalationRequired`, calling `create_request("r3", SHA_A[:7], ...)` + `record_review(...)` succeeds, and `check_merge(SHA_A[:7])` / `check_push(SHA_A[:7])` return `True`. Likewise `amend(SHA_A, SHA_A[:7], ...)` bypasses the `old_sha == new_sha` check.
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude"); l.record_review("r1", "codex", "NeedsRevision")
  l.create_request("r2", SHA_A, "claude"); l.record_review("r2", "codex", "NeedsRevision")
  # SHA_A is now EscalationRequired
  l.create_request("r3", SHA_A[:7], "claude")
  l.record_review("r3", "codex", "Approved")
  assert l.check_merge(SHA_A[:7])[0] is True  # Shadow commit approved!
  ```

### 4. Unlimited fan-out amends from a single approved review
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L315-L374), [policy.py](file:///tmp/repo/policy.py#L77-L78)
- **Root cause**: `amend()` only increments depth on `new_rec` without recording on `source_rec` that it has already been amended.
- **Impact**: [SPEC.md](file:///tmp/repo/SPEC.md#L37) states "At most **1** amend per approved review (`amend_depth <= 1`)". Even if chaining is blocked, one approved review on `SHA_A` can be amended onto arbitrarily many target commits (`SHA_A -> SHA_B`, `SHA_A -> SHA_C`, `SHA_A -> SHA_D`, ...).
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude")
  l.record_review("r1", "codex", "Approved")
  l.amend(SHA_A, SHA_B, "amend 1", verified_cmd_ok=True)
  l.amend(SHA_A, SHA_C, "amend 2 from same review", verified_cmd_ok=True)  # Succeeds!
  ```

### 5. Invalid input types raise raw `TypeError`/`AttributeError` instead of `LedgerError`
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [ledger.py](file:///tmp/repo/ledger.py#L100), [policy.py](file:///tmp/repo/policy.py#L21), [models.py](file:///tmp/repo/models.py#L42-L63)
- **Root cause**: Multiple entrypoints fail to validate input types before iterating, calling string methods, or hashing:
  - `changed_paths=123` -> `TypeError` at `list(changed_paths)` ([ledger.py](file:///tmp/repo/ledger.py#L55)).
  - `changed_paths=[123]` or `changed_paths=b"security/a.py"` -> `AttributeError` at `raw.strip()` in `is_protected_change()` ([policy.py](file:///tmp/repo/policy.py#L21)).
  - `verdict=[]` -> `TypeError: unhashable type: 'list'` at `verdict not in VALID_VERDICTS` ([ledger.py](file:///tmp/repo/ledger.py#L100)).
  - `required_unverified=123` -> `TypeError` at `for raw in items:` ([models.py](file:///tmp/repo/models.py#L56)).
- **Impact**: Violates [SPEC.md](file:///tmp/repo/SPEC.md#L6) ("Every invariant violation MUST raise `LedgerError(ValueError)`").
- **Reproduction**:
  ```python
  l = ReviewLedger(path)
  l.create_request("r1", SHA_A, "claude", changed_paths=[123])  # AttributeError, not LedgerError
  l.create_request("r1", SHA_A, "claude")
  l.record_review("r1", "codex", [])  # TypeError, not LedgerError
  ```

---

## Minors

### 1. `amend` leaves existing `Pending` request on `new_commit_sha` unsuperseded, preserves `reopen_pending`, and truncates `new_sha[:12]` in `new_rid`
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L339-L341), [ledger.py](file:///tmp/repo/ledger.py#L367-L371)
- **Details**: If `new_commit_sha` had an active `Pending` request, `amend()` replaces `active_request_id` without marking the old request `"Superseded"`. It resets `revision_rounds = 0` but does not clear `reopen_pending`. Also, deriving `new_rid = f"{old_rid}@amend:{new_sha[:12]}"` risks collisions for distinct commits sharing a 12-char prefix.

### 2. `normalize_path` edge cases (`"/"`, `"security/."`, and repo-escaping `..`)
- **Evidence**: [models.py](file:///tmp/repo/models.py#L33-L39)
- **Details**:
  - `normalize_path("/")` returns `""` (empty string) instead of raising `LedgerError`.
  - `normalize_path("security/.")` or `normalize_path("security/")` returns `"security"` (trailing slash stripped), which does not match `PROTECTED_PREFIXES = ("security/", "auth/", "infra/")`.
  - `normalize_path("../security/policy.py")` and `normalize_path("a/../../security/policy.py")` yield `"../security/policy.py"` rather than rejecting repo-root escape (`..`).

### 3. `normalize_sha` has no 40-character upper length bound
- **Evidence**: [models.py](file:///tmp/repo/models.py#L24-L30)
- **Details**: `len(cleaned) < 7` rejects too-short strings, but hex strings longer than 40 characters (e.g. `"a" * 64`) are silently accepted despite [SPEC.md](file:///tmp/repo/SPEC.md#L49) specifying a 40-char commit SHA or `>= 7`-char prefix.

### 4. `JsonStore.save` leaves `mkdir`/`mkstemp` outside `try/except` and mishandles `UnicodeEncodeError`
- **Evidence**: [storage.py](file:///tmp/repo/storage.py#L62-L75)
- **Details**: `self.path.parent.mkdir(...)` and `tempfile.mkstemp(...)` run before the `try ... except OSError` block, so IO/permission errors there raise raw `OSError` instead of `LedgerError`. Additionally, because `json.dumps(..., ensure_ascii=False)` allows lone UTF-16 surrogates (e.g., `"\ud800"`) while `fh.write(payload)` uses `utf-8`, writing surrogate strings raises `UnicodeEncodeError` (`ValueError`, not `OSError`), bypassing cleanup and leaving `.ledger_*.tmp` behind.

### 5. `check_push` does not strictly validate `allow_tier0` as `bool` and omits `tier == 0` fallback check
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L395), [ledger.py](file:///tmp/repo/ledger.py#L405)
- **Details**: Passing a non-boolean truthy value like `allow_tier0="false"` bypasses the tier-0 push block (`not "false"` is `False`). Also, unlike `policy.py:73`, `check_push` checks only `cached.get("self_audit")` rather than `rec.get("self_audit") or rec.get("tier") == 0`.

### 6. `escalate` on a `Pending` request followed by `reopen_once` + `create_request` leaves stale `"EscalationRequired"` request status
- **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L68), [ledger.py](file:///tmp/repo/ledger.py#L266)
- **Details**: Escalating a `Pending` request changes its status to `"EscalationRequired"`. After `reopen_once`, creating a new request checks `status == "Pending"` before marking `"Superseded"`, so the old request remains `"EscalationRequired"`.

---

Verdict: NEEDS_REVISION

