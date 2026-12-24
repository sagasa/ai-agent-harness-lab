## Blockers

1. **B1 — Historical/superseded approvals pass `check_push` after disk reload (and after any in-memory rollback), breaking gate symmetry** ([SPEC.md](file:///tmp/repo/SPEC.md#L4), [SPEC.md](file:///tmp/repo/SPEC.md#L50))
   - **Evidence**: [index.py](file:///tmp/repo/index.py#L25-L30), [ledger.py](file:///tmp/repo/ledger.py#L380-L407), and rollback handlers at [ledger.py](file:///tmp/repo/ledger.py#L86-L88) (plus lines 181–183, 218–224, 250–252, 273–275, 311–313, 376–378).
   - **Violation**: `CommitIndex.rebuild` populates `_approved_cache[sha]` from *every* record in `state["records"].values()` with `status == "Approved"` and empty `required_unverified`, never checking `rec["review_id"] == state["commits"][sha]["active_request_id"]` and never clearing `_approved_cache[sha]` when a newer active request is `Pending`, `NeedsRevision`, or `PendingUnverified`. `check_merge` evaluates `cstate["active_request_id"]`, whereas `check_push` trusts `self.index.get_cached_approval(sha)`. Reloading `ReviewLedger(path)`—or triggering *any* exception that calls `self.index.rebuild(self.state)` in memory—causes `check_push` to accept a commit based on a superseded approval while `check_merge` rejects it.
   - **Minimal counterexample**:
     ```python
     L = ReviewLedger(path)
     L.create_request("r1", SHA_A, "claude")
     L.record_review("r1", "codex", "Approved")
     L.create_request("r2", SHA_A, "claude")
     L.record_review("r2", "codex", "NeedsRevision")
     reloaded = ReviewLedger(path)
     reloaded.check_merge(SHA_A)  # -> (False, 'Active review r2 is NeedsRevision')
     reloaded.check_push(SHA_A)   # -> (True, 'Push allowed by r1')
     ```

2. **B2 — Chained `amend` (`amend_depth > 1`) succeeds after reloading from disk because `_strip_transient` drops `_amend_depth`** ([SPEC.md](file:///tmp/repo/SPEC.md#L37))
   - **Evidence**: [storage.py](file:///tmp/repo/storage.py#L32-L38), [storage.py](file:///tmp/repo/storage.py#L64), [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77).
   - **Violation**: Cross-module persistence boundary bug: `ledger.py` stores amend depth under underscore-prefixed `"_amend_depth"`, and `policy.check_amend_eligibility` only checks `source_record.get("_amend_depth", 0) >= 1` (ignoring persisted `"amended_from"`). `JsonStore.save` strips all keys starting with `"_"` via `_strip_transient`, erasing `"_amend_depth"` from JSON on disk. Reloading resets `_amend_depth` to `0` and permits unlimited chained amends.
   - **Minimal counterexample**:
     ```python
     L = ReviewLedger(path)
     L.create_request("r1", SHA_A, "claude")
     L.record_review("r1", "codex", "Approved")
     L.amend(SHA_A, SHA_B, "fix 1", verified_cmd_ok=True)
     L2 = ReviewLedger(path)
     L2.amend(SHA_B, SHA_C, "fix 2", verified_cmd_ok=True)  # Succeeds instead of raising LedgerError
     ```

3. **B3 — Un-normalized protected paths (`./`, `..`) bypass `tier=1` same-provider protection** ([SPEC.md](file:///tmp/repo/SPEC.md#L14), [SPEC.md](file:///tmp/repo/SPEC.md#L19))
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24), vs. [models.py](file:///tmp/repo/models.py#L33-L47).
   - **Violation**: Cross-module boundary leak: `create_request` evaluates `policy.is_protected_change(raw_paths)` *before* `models.normalize_changed_paths(raw_paths)`. `is_protected_change` only runs `raw.strip().replace("\\", "/").lstrip("/")` without `posixpath.normpath` or stripping `./`. Protected paths containing `.` or `..` segments normalize to `security/...`, `auth/...`, or `infra/...` in `req["changed_paths"]` while recording `req["protected"] = False` (and conversely `security/../README.md` sets `protected = True`).
   - **Minimal counterexample**:
     ```python
     L.create_request("r1", SHA_A, "claude", changed_paths=["./security/policy.py", "src/../auth/k.py"])
     L.record_review("r1", "claude", "Approved", tier=1, independent_session=True)  # Succeeds; check_push passes
     ```

4. **B4 — Ambiguous short-SHA prefixes silently resolve to the first registered commit instead of raising `LedgerError`** ([SPEC.md](file:///tmp/repo/SPEC.md#L48-L49))
   - **Evidence**: [index.py](file:///tmp/repo/index.py#L37-L45), used by [ledger.py](file:///tmp/repo/ledger.py#L278), [ledger.py](file:///tmp/repo/ledger.py#L322), [ledger.py](file:///tmp/repo/ledger.py#L381), and [ledger.py](file:///tmp/repo/ledger.py#L396).
   - **Violation**: `CommitIndex.resolve_commit_sha` returns immediately on the *first* `sha` in `self._commits` matching `sha.startswith(ref)` without checking for multiple matches. An unapproved commit sharing a `>=7`-char prefix with an earlier approved commit is accepted when queried via that prefix.
   - **Minimal counterexample**:
     ```python
     L.create_request("r1", "a1b2c3d000000000000000000000000000000001", "claude")
     L.record_review("r1", "codex", "Approved")
     L.create_request("r2", "a1b2c3d000000000000000000000000000000002", "claude")
     L.record_review("r2", "codex", "NeedsRevision")
     L.check_merge("a1b2c3d")  # -> (True, 'Merge allowed by r1') instead of raising LedgerError
     ```

5. **B5 — `resolve_unverified` accepts superseded `review_id`s and `EscalationRequired` commits, and resolving a superseded review unlocks `check_push` in memory** ([SPEC.md](file:///tmp/repo/SPEC.md#L44-L45), [SPEC.md](file:///tmp/repo/SPEC.md#L50))
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L226-L241), [index.py](file:///tmp/repo/index.py#L51-L56).
   - **Violation**: `_apply_resolve_one` checks neither `cstate.get("active_request_id") == rid` nor `cstate.get("escalated")`, and unconditionally calls `self.index.on_record_updated(rec["commit_sha"], rec)` (line 240). Clearing the last unverified item on a *superseded* `PendingUnverified` record transitions that old record to `"Approved"` and writes it into `CommitIndex._approved_cache[sha]`, causing `check_push` to return `(True, ...)` in memory even while the active review is `NeedsRevision`. It also mutates records on commits in `EscalationRequired`.
   - **Minimal counterexample**:
     ```python
     L.create_request("r1", SHA_A, "claude")
     L.record_review("r1", "codex", "PendingUnverified", required_unverified=["U1"])
     L.create_request("r2", SHA_A, "claude")
     L.record_review("r2", "codex", "NeedsRevision")
     L.resolve_unverified("r1", "U1", "late evidence")  # Succeeds on superseded r1
     L.check_push(SHA_A)  # -> (True, 'Push allowed by r1') while active r2 is NeedsRevision

     L.create_request("r3", SHA_B, "claude")
     L.record_review("r3", "codex", "PendingUnverified", required_unverified=["U1", "U2"])
     L.escalate("r3", "blocked")
     L.resolve_unverified("r3", "U1", "ev")  # Succeeds while SHA_B is EscalationRequired
     ```

6. **B6 — `record_batch` rollback corrupts nested lists in memory because `clone_state` is shallow** ([SPEC.md](file:///tmp/repo/SPEC.md#L40))
   - **Evidence**: [storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L189-L224), [ledger.py](file:///tmp/repo/ledger.py#L235-L236).
   - **Violation**: `clone_state` copies each request/record/commit dict only one level deep (`dict(v)`), aliasing nested mutable lists (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) between `snap` and `self.state`. If an `"op": "resolve"` item mutates `rec["required_unverified"]` and `rec["resolved_unverified"]` in place and a subsequent item in `record_batch` fails, `self.state = snap` restores `rec["status"] = "PendingUnverified"` while keeping the mutated lists—leaving the record permanently wedged (`PendingUnverified` with `required_unverified == []`) and persisted to disk on the next save.
   - **Minimal counterexample**:
     ```python
     L.create_request("r1", SHA_A, "claude")
     L.record_review("r1", "codex", "Approved", required_unverified=["U1"])
     L.record_batch([
         {"op": "resolve", "review_id": "r1", "item_id": "U1", "evidence": "ok"},
         {"op": "resolve", "review_id": "r1", "item_id": "MISSING", "evidence": "ok"},
     ])  # Raises LedgerError, but r1 now has status='PendingUnverified' and required_unverified=[]
     ```

7. **B7 — Recording `PendingUnverified` clears `reopen_pending` and resets `revision_rounds` to `0`, defeating the `reopen_once` single-round limit** ([SPEC.md](file:///tmp/repo/SPEC.md#L29))
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L143-L153), [ledger.py](file:///tmp/repo/ledger.py#L237-L240).
   - **Violation**: In `_apply_record_one`, the `else:` branch of `if status == "NeedsRevision":` runs for `"PendingUnverified"` as well as `"Approved"`, resetting `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`. After `resolve_escalation(sha, "reopen_once", ...)`, recording an unverified `PendingUnverified` review clears the reopen restriction and grants two fresh `NeedsRevision` rounds if later superseded and rejected.
   - **Minimal counterexample**:
     ```python
     L.create_request("r1", SHA_A, "claude"); L.record_review("r1", "codex", "NeedsRevision")
     L.create_request("r2", SHA_A, "claude"); L.record_review("r2", "codex", "NeedsRevision")
     L.resolve_escalation(SHA_A, "reopen_once", "one retry")
     L.create_request("r3", SHA_A, "claude")
     L.record_review("r3", "codex", "PendingUnverified", required_unverified=["U1"])
     L.create_request("r4", SHA_A, "claude")
     rec = L.record_review("r4", "codex", "NeedsRevision")
     # rec["status"] is "NeedsRevision" (escalated=False, revision_rounds=1) instead of "EscalationRequired"
     ```

8. **B8 — Boolean `tier` values (`True` / `False`) are accepted as `1` / `0` instead of raising `LedgerError`** ([SPEC.md](file:///tmp/repo/SPEC.md#L10))
   - **Evidence**: [policy.py](file:///tmp/repo/policy.py#L9-L13).
   - **Violation**: `validate_tier` uses `isinstance(tier, int)` without excluding `isinstance(tier, bool)`. Because `bool` subclasses `int` in Python, `tier=True` is accepted as `tier=1` and `tier=False` as `tier=0`.
   - **Minimal counterexample**:
     ```python
     L.create_request("r1", SHA_A, "claude")
     L.record_review("r1", "claude", "Approved", tier=True, independent_session=True)  # Succeeds with tier=1
     ```

9. **B9 — `normalize_unverified` splits bare `str` inputs into characters (and turns `""` into `Approved`) instead of raising `LedgerError`** ([SPEC.md](file:///tmp/repo/SPEC.md#L43))
   - **Evidence**: [models.py](file:///tmp/repo/models.py#L50-L63).
   - **Violation**: `normalize_unverified` does not enforce `isinstance(items, (list, tuple))` (or reject `str`). Passing `required_unverified="U1"` splits characters into `["U", "1"]`; passing `required_unverified=""` returns `[]` (allowing `verdict="Approved"` to record `status="Approved"`); passing `set`/`dict` is also accepted.
   - **Minimal counterexample**:
     ```python
     L.create_request("r1", SHA_A, "claude")
     L.record_review("r1", "codex", "Approved", required_unverified="U1")  # -> required_unverified=['U', '1']
     L.create_request("r2", SHA_B, "claude")
     L.record_review("r2", "codex", "Approved", required_unverified="")    # -> status='Approved', required_unverified=[]
     ```

---

## Majors

1. **M1 — Underscore-prefixed `review_id`s are deleted from `requests` and `records` on save by `_strip_transient`, losing approvals on reload and crashing `create_request` with `KeyError`**
   - **Evidence**: [storage.py](file:///tmp/repo/storage.py#L32-L38), [storage.py](file:///tmp/repo/storage.py#L64), [ledger.py](file:///tmp/repo/ledger.py#L51), [ledger.py](file:///tmp/repo/ledger.py#L68).
   - **Impact**: `review_id` is allowed to start with `"_"` (e.g., `"_rev1"`), which becomes a dict key in `state["requests"]` and `state["records"]` while remaining a string value in `state["commits"][sha]["active_request_id"]`. `_strip_transient` recursively strips every `"_"`-prefixed dict key at all depths on `save()`, erasing the request and record from disk while leaving `active_request_id = "_rev1"`. After reload, `check_merge`/`check_push` return `False`, and `create_request("rev2", SHA_A, "claude")` raises raw `KeyError: '_rev1'` at `self.state["requests"][prev_id]["status"]`.
   - **Minimal counterexample**:
     ```python
     L = ReviewLedger(path)
     L.create_request("_rev1", SHA_A, "claude")
     L.record_review("_rev1", "codex", "Approved")
     L2 = ReviewLedger(path)
     L2.check_merge(SHA_A)                       # -> (False, 'Active review request is Pending')
     L2.create_request("rev2", SHA_A, "claude")  # -> KeyError: '_rev1'
     ```

2. **M2 — `escalate` accepts stale/superseded `review_id`s, allowing `amend` to carry an active approval out of an `EscalationRequired` commit**
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L254-L275), [ledger.py](file:///tmp/repo/ledger.py#L327-L337).
   - **Impact**: `escalate(review_id, reason)` does not check `cstate.get("active_request_id") == rid`. Escalating a superseded `review_id` sets `cstate["escalated"] = True` while leaving the commit's active record in `status == "Approved"`. Because `amend` checks `new_cstate["escalated"]` (line 336) but never checks `old_cstate["escalated"]` (lines 327–331), `amend(SHA_A, SHA_B, ...)` succeeds from a commit currently in `EscalationRequired`.
   - **Minimal counterexample**:
     ```python
     L.create_request("r1", SHA_A, "claude"); L.record_review("r1", "codex", "NeedsRevision")
     L.create_request("r2", SHA_A, "claude"); L.record_review("r2", "codex", "Approved")
     L.escalate("r1", "stale dispute")  # SHA_A is now escalated=True
     L.amend(SHA_A, SHA_B, "escape escalation", verified_cmd_ok=True)  # Succeeds; check_push(SHA_B) is True
     ```

3. **M3 — `normalize_sha` accepts short prefixes (`7..39` chars) and overlong hex strings (`>40` chars) as commit SHAs, enabling prefix self-amend and lookup shadowing**
   - **Evidence**: [models.py](file:///tmp/repo/models.py#L24-L30), [ledger.py](file:///tmp/repo/ledger.py#L52), [ledger.py](file:///tmp/repo/ledger.py#L322-L325), [index.py](file:///tmp/repo/index.py#L39-L41).
   - **Impact**: `create_request` and `amend` (`new_commit_sha`) use `normalize_sha` (`len(cleaned) >= 7`, no upper bound or `== 40` check). Consequently, `amend(SHA_A, SHA_A[:7], "fix", verified_cmd_ok=True)` resolves `old_sha` to 40-char `SHA_A` and `new_sha` to 7-char `SHA_A[:7]`, passes `old_sha != new_sha`, and registers `SHA_A[:7]` in `self._commit_set`, where `if ref in self._commit_set: return ref` (`index.py:40`) permanently shadows `SHA_A`. Overlong non-SHA strings (`"a" * 64`) are also accepted.

4. **M4 — Invalid `changed_paths` / `required_unverified` types leak `TypeError` and `AttributeError` instead of `LedgerError`** ([SPEC.md](file:///tmp/repo/SPEC.md#L6))
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L20-L22), [models.py](file:///tmp/repo/models.py#L56).
   - **Impact**: `SPEC.md` §1 requires every invariant violation to raise `LedgerError(ValueError)`. Calling `create_request("r1", SHA_A, "claude", changed_paths=123)` raises `TypeError`; `create_request("r1", SHA_A, "claude", changed_paths=[123])` raises `AttributeError` in `policy.is_protected_change` before `models.normalize_path` runs; and `record_review("r1", "codex", "Approved", required_unverified=123)` raises `TypeError`.

5. **M5 — `test_ledger.py` omits post-reload, ambiguity, path-normalization, and nested-rollback tests for explicit `SPEC.md` mandates**
   - **Evidence**: [test_ledger.py](file:///tmp/repo/test_ledger.py#L32-L36), [test_ledger.py](file:///tmp/repo/test_ledger.py#L49-L52), [test_ledger.py](file:///tmp/repo/test_ledger.py#L78-L84), [test_ledger.py](file:///tmp/repo/test_ledger.py#L104-L141), [test_ledger.py](file:///tmp/repo/test_ledger.py#L161-L182).
   - **Impact**: `test_needs_revision_blocks_both_gates_in_memory` and `test_amend_carries_approval_and_blocks_chain_in_memory` test only in-memory state despite `SPEC.md` lines 37 and 50 mandating post-reload behavior (masking B1 and B2); `test_batch_happy_path_and_new_record_rollback` tests only new-record insertion rollback, not `"op": "resolve"` nested-list rollback (masking B6); and there are zero tests for ambiguous short SHAs (B4), `./` or `..` protected paths (B3), boolean `tier` rejection (B8), bare-`str` `required_unverified` rejection (B9), `PendingUnverified` after `reopen_once` (B7), or `resolve_unverified` on superseded/escalated reviews (B5).

---

## Minors

1. **m1 — `models.normalize_path` accepts degenerate (`"/"`, `"."`) and parent-escaping (`"../..."`) paths**: In [models.py](file:///tmp/repo/models.py#L33-L39), `normalize_path("/")` returns `""` (empty string), `normalize_path(".")` returns `"."`, and `normalize_path("../security/a.py")` preserves leading `"../"` segments escaping the repository root without raising `LedgerError`.
2. **m2 — `amend` does not mark a pre-existing `"Pending"` request on `new_commit_sha` as `"Superseded"`**: In [ledger.py](file:///tmp/repo/ledger.py#L369-L371) (cf. [ledger.py](file:///tmp/repo/ledger.py#L67-L69)), overwriting `new_cstate["active_request_id"] = new_rid` leaves any prior `"Pending"` request in `state["requests"]` with `"status": "Pending"` (and leaves `new_cstate["reopen_pending"]` untouched).
3. **m3 — Over-broad `except KeyError` in `record_batch`, pre-snapshot mutation in `amend`, and unwrapped `mkdir`/`mkstemp` `OSError` in `JsonStore.save`**: [ledger.py](file:///tmp/repo/ledger.py#L217-L220) rewrites *any* `KeyError` inside `_apply_record_one`/`_apply_resolve_one` into `"Missing batch field"`; [ledger.py](file:///tmp/repo/ledger.py#L327-L333) calls mutating `self._commit_entry(old_sha)` before `clone_state`; and [storage.py](file:///tmp/repo/storage.py#L63-L65) runs `mkdir` and `mkstemp` outside the `try ... except OSError` wrapper.

---

## Required-Unverified

1. **RU1 — Precedence between `tier=0` (`self_audit=True`) and `resolve_escalation(..., "accept_current", ...)` (`human_override=True`) in `check_push`**: In [ledger.py](file:///tmp/repo/ledger.py#L304-L307) and [ledger.py](file:///tmp/repo/ledger.py#L405), accepting an escalated `tier=0` review sets `human_override=True` while preserving `self_audit=True`, so `check_push(sha, allow_tier0=False)` remains blocked. `SPEC.md` (§2 line 20, §3 line 28, §6 line 51) does not define whether `human_override=True` should remain subject to `allow_tier0=False` (preventing `tier=0` laundering via escalation) or override it.
2. **RU2 — Eligibility of unrecorded `Pending` requests for `escalate` and post-`reopen_once` state**: [SPEC.md](file:///tmp/repo/SPEC.md#L25-L29) does not state whether `escalate(review_id, reason)` may target an unrecorded `Pending` request. In [ledger.py](file:///tmp/repo/ledger.py#L254-L307), escalating a `Pending` request succeeds, after which `accept_current` fails (`No active recorded review`) while `reopen_once` leaves `active_request_id` pointing to that request (with `req["status"] == "EscalationRequired"` yet still recordable via `record_review`).
3. **RU3 — Non-boolean arguments for `allow_tier0` / cross-provider `independent_session`, and empty `record_batch([])` behavior**: Unlike `tier`, `verified_cmd_ok`, and same-provider `tier=1` `independent_session`, [SPEC.md](file:///tmp/repo/SPEC.md) does not specify whether non-bool truthy arguments to `check_push(..., allow_tier0=...)` ([ledger.py](file:///tmp/repo/ledger.py#L395)) or cross-provider `independent_session` ([policy.py](file:///tmp/repo/policy.py#L48-L54)) must raise `LedgerError`, nor whether `record_batch([])` ([ledger.py](file:///tmp/repo/ledger.py#L187-L188)) must raise `LedgerError` vs. act as a no-op.
4. **RU4 — Resetting `revision_rounds` upon final `resolve_unverified` transition to `Approved`**: When fixing B7 ([ledger.py](file:///tmp/repo/ledger.py#L143-L153), [ledger.py](file:///tmp/repo/ledger.py#L237-L240)), `SPEC.md` §3 line 29 explicitly forbids resetting `revision_rounds` or clearing `reopen_once` when `PendingUnverified` is recorded, implying—though not explicitly stating—that `revision_rounds` and `reopen_pending` should reset once all `required_unverified` items on the active review are resolved and status transitions to `Approved`.

---

## Notes

- **Explicit v1 Non-Goals excluded**: Per [SPEC.md](file:///tmp/repo/SPEC.md#L53-L57) Section 7, multi-process/distributed file locking around `JsonStore`, relational/remote database backends, cryptographic signing/tamper-proofing of `ledger.json`, and multi-user RBAC/OAuth are intentional v1 Non-Goals and were excluded from severity findings.
- **Architectural pattern behind cross-module bugs**: Most high-severity defects stem from three boundary disconnects: (1) `CommitIndex._approved_cache` acting as an unverified secondary source of truth for `check_push` independent of `commits[sha]["active_request_id"]`; (2) `storage.py` applying untyped structural helpers (`clone_state` 1-level copy, `_strip_transient` global `"_"` key filter) that violate `ledger.py`/`policy.py` invariants; and (3) `policy.is_protected_change` re-implementing partial path cleaning instead of consuming `models.normalize_changed_paths`.

Verdict: NEEDS_REVISION

