## Blockers

### B1. Superseded approvals bypass `check_push` after reload and after any failed-operation rollback
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L50) (Section 6: both gates MUST evaluate ONLY the commit's current active review, never historical superseded approvals, both in memory and after reloading from disk).
- **Evidence:**
  - [index.py](file:///tmp/repo/index.py#L25-L30): `CommitIndex.rebuild` scans all historical entries in `state["records"].values()` and caches any record with `status == "Approved"` and empty `required_unverified` into `self._approved_cache[sha]`, completely ignoring `state["commits"][sha]["active_request_id"]`.
  - [ledger.py](file:///tmp/repo/ledger.py#L402-L407): `check_push` trusts `self.index.get_cached_approval(sha)` without verifying `cached["review_id"] == cstate["active_request_id"]`.
  - Every mutating method's `except` block ([ledger.py](file:///tmp/repo/ledger.py#L87), [ledger.py](file:///tmp/repo/ledger.py#L182), [ledger.py](file:///tmp/repo/ledger.py#L223), etc.) calls `self.index.rebuild(self.state)`, triggering the same resurrection **in memory** whenever any unrelated operation fails.
- **Minimal counterexample:**
  1. `create_request("rev-1", SHA_A, "claude")` → `record_review("rev-1", "codex", "Approved")`
  2. `create_request("rev-2", SHA_A, "claude")` → `record_review("rev-2", "codex", "NeedsRevision")` (or leave `rev-2` `Pending` / `PendingUnverified`)
  3. Reload `reloaded = ReviewLedger(db_path)` (or trigger any failing call such as `record_review("missing", "codex", "Approved")`).
  4. **Observed:** `check_merge(SHA_A)` → `(False, "Active review rev-2 is NeedsRevision")`, while `check_push(SHA_A)` → `(True, "Push allowed by rev-1")`.

### B2. Chained `amend` depth is stripped on save, allowing unlimited chained amends after reload
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L37) (Section 4.4: `amend_depth <= 1`; chained amend on `new_commit_sha` MUST raise `LedgerError`, including after reloading from disk).
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), and [policy.py](file:///tmp/repo/policy.py#L77) store and check amend depth under the underscore-prefixed key `"_amend_depth"`.
  - [storage.py](file:///tmp/repo/storage.py#L32-L38) and [storage.py](file:///tmp/repo/storage.py#L64): `_strip_transient` strips every dict key starting with `"_"` before JSON serialization, erasing `"_amend_depth"` on every `save()`. On reload, `source_record.get("_amend_depth", 0)` resets to `0`.
- **Minimal counterexample:**
  1. `create_request("rev-1", SHA_A, "claude")` → `record_review("rev-1", "codex", "Approved")`
  2. `amend(SHA_A, SHA_B, "fix typo", verified_cmd_ok=True)`
  3. Reload `reloaded = ReviewLedger(db_path)` → `reloaded.amend(SHA_B, SHA_C, "chained", verified_cmd_ok=True)`.
  4. **Observed:** Succeeds with `status="Approved"` instead of raising `LedgerError`.

### B3. Shallow state snapshot breaks `record_batch` atomicity and corrupts in-memory records on rollback
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L40) (Section 5: on batch failure, neither disk state nor in-memory state — including nested lists/dicts inside existing records and commits — may reflect partial mutations).
- **Evidence:**
  - [storage.py](file:///tmp/repo/storage.py#L22-L29): `clone_state` performs only a shallow `dict(v)` copy per request/record/commit, sharing mutable list references (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) between `snap` and `self.state`.
  - [ledger.py](file:///tmp/repo/ledger.py#L235-L236): `_apply_resolve_one` mutates `rec["required_unverified"].remove(target)` and `rec["resolved_unverified"].append(...)` in place; when a later batch item fails ([ledger.py](file:///tmp/repo/ledger.py#L221-L224)), restoring `self.state = snap` restores the mutated lists.
- **Minimal counterexample:**
  1. `create_request("rev-1", SHA_A, "claude")` → `record_review("rev-1", "codex", "Approved", required_unverified=["U1"])`
  2. Call `record_batch([{"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ok"}, {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"}])` → raises `LedgerError`.
  3. **Observed:** In memory, `state["records"]["rev-1"]` is permanently wedged with `status="PendingUnverified"`, `required_unverified=[]`, and `resolved_unverified=[{"item_id": "U1", "evidence": "ok"}]` (which is then written to disk on the next unrelated `save()`).

### B4. Protected-path check evaluates raw unnormalized paths, allowing `tier=1` same-provider bypass via `./` and `..`
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L14) and [SPEC.md](file:///tmp/repo/SPEC.md#L19) (Section 2: protected status must be evaluated on the normalized POSIX path resolving `.`/`..` and stripping leading `./` or `/`).
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L55-L57): calls `is_protected_change(raw_paths)` **before** `normalize_changed_paths(raw_paths)`.
  - [policy.py](file:///tmp/repo/policy.py#L16-L24): `is_protected_change` only runs `raw.strip().replace("\\", "/").lstrip("/")` without calling `posixpath.normpath` or `models.normalize_path`.
- **Minimal counterexample:**
  1. `create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py"])` and `create_request("rev-2", SHA_B, "claude", changed_paths=["src/../auth/login.py"])`.
  2. `record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)` and `record_review("rev-2", "claude", "Approved", tier=1, independent_session=True)`.
  3. **Observed:** Both store `protected=False` and succeed with `status="Approved"` instead of raising `LedgerError`. (Conversely, `changed_paths=["security/../docs/readme.md"]` normalizes to `["docs/readme.md"]` yet is falsely flagged `protected=True`.)

### B5. Boolean `tier` values (`True`/`False`) are accepted instead of rejected
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L10) (Section 2: `tier` MUST be an exact integer in `{0, 1, 2}`; booleans `True`/`False` MUST raise `LedgerError`).
- **Evidence:** [policy.py](file:///tmp/repo/policy.py#L9-L13): `validate_tier` checks `if not isinstance(tier, int) or tier not in (0, 1, 2):`. Because `bool` subclasses `int` in Python, `True` passes as `1` and `False` passes as `0`.
- **Minimal counterexample:**
  1. `create_request("rev-1", SHA_A, "claude")` → `record_review("rev-1", "claude", "Approved", tier=True, independent_session=True)` → succeeds with `tier=1, self_audit=False`.
  2. `create_request("rev-2", SHA_B, "claude")` → `record_review("rev-2", "claude", "Approved", tier=False)` → succeeds with `tier=0, self_audit=True`.

### B6. Recording `PendingUnverified` clears `reopen_pending` and resets `revision_rounds` to `0`
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L29) (Section 3: recording `PendingUnverified` MUST NOT clear the reopen restriction or reset `revision_rounds` back to `0` to grant two fresh rejection rounds).
- **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L143-L152): any `status != "NeedsRevision"` — including `"PendingUnverified"` — enters the `else:` branch and executes `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`.
- **Minimal counterexample:**
  1. Two `NeedsRevision` rounds on `SHA_A` (`rev-1`, `rev-2`) → `EscalationRequired`.
  2. `resolve_escalation(SHA_A, "reopen_once", "one last chance")`.
  3. `create_request("rev-3", SHA_A, "claude")` → `record_review("rev-3", "codex", "Approved", required_unverified=["U1"])` (`PendingUnverified`).
  4. `create_request("rev-4", SHA_A, "claude")` → `record_review("rev-4", "codex", "NeedsRevision")`.
  5. **Observed:** Returns `status="NeedsRevision"` (`escalated=False`, `revision_rounds=1`) instead of `EscalationRequired`, granting another `create_request` and rejection round.

### B7. `resolve_unverified` accepts superseded `review_id` and `EscalationRequired` commits, enabling an in-memory `check_push` bypass
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L44-L45) and [SPEC.md](file:///tmp/repo/SPEC.md#L50) (Section 6: `resolve_unverified` MUST reject non-active/superseded `review_id` and commits in `EscalationRequired`).
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L226-L241): `_apply_resolve_one` never checks `cstate["active_request_id"] == rid` or `cstate["escalated"]`.
  - [ledger.py](file:///tmp/repo/ledger.py#L240) and [index.py](file:///tmp/repo/index.py#L51-L56): calls `self.index.on_record_updated(rec["commit_sha"], rec)`, blindly inserting the superseded record into `_approved_cache`.
- **Minimal counterexamples:**
  - **Superseded bypass:** `rev-1` `PendingUnverified(["U1"])` → `create_request("rev-2", SHA_A, "claude")` → `record_review("rev-2", "codex", "NeedsRevision")` → `resolve_unverified("rev-1", "U1", "ev")` succeeds and overwrites `_approved_cache[SHA_A]`, so `check_push(SHA_A)` returns `(True, "Push allowed by rev-1")` **in memory** while `check_merge(SHA_A)` returns `False`.
  - **Escalated commit mutation:** `rev-3` `PendingUnverified(["U1"])` → `escalate("rev-3", "blocked")` → `resolve_unverified("rev-3", "U1", "ev")` succeeds and empties `required_unverified` while `SHA_B` is `EscalationRequired`.

### B8. Ambiguous short-SHA prefixes silently return the first matching commit instead of raising `LedgerError`
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L49) (Section 6: if a prefix matches more than one known commit, MUST raise `LedgerError`).
- **Evidence:** [index.py](file:///tmp/repo/index.py#L37-L45): `resolve_commit_sha` returns immediately on the first `sha.startswith(ref)` match instead of detecting multiple matches. Used by `check_merge`, `check_push`, `amend`, and `resolve_escalation` ([ledger.py](file:///tmp/repo/ledger.py#L278), [ledger.py](file:///tmp/repo/ledger.py#L322), [ledger.py](file:///tmp/repo/ledger.py#L381), [ledger.py](file:///tmp/repo/ledger.py#L396)).
- **Minimal counterexample:**
  1. Register `SHA_A = "a1b2c3d4e5f60000000000000000000000000001"` (`Approved`) and `SHA_A2 = "a1b2c3d4e5f60000000000000000000000000002"` (`NeedsRevision`).
  2. Call `check_merge("a1b2c3d")` and `check_push("a1b2c3d")`.
  3. **Observed:** Both return `(True, "... allowed by rev-1")` instead of raising `LedgerError`.

---

## Majors

### M1. `required_unverified` splits bare strings into characters, accepts non-list/tuple iterables, and leaks `TypeError`
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L43) (Section 6: MUST be a list/tuple of non-empty strings; bare `str` MUST raise `LedgerError`) and [SPEC.md](file:///tmp/repo/SPEC.md#L6) (Section 1: all invariant violations raise `LedgerError`).
- **Evidence:** [models.py](file:///tmp/repo/models.py#L50-L63): `normalize_unverified` iterates `for raw in items:` without checking `isinstance(items, (list, tuple))`.
- **Minimal counterexample:** `record_review("rev-1", "codex", "Approved", required_unverified="U1")` stores `required_unverified=["U", "1"]`; passing `required_unverified=123` raises `TypeError` instead of `LedgerError`.

### M2. `escalate` accepts stale `review_id` and `amend` ignores source `escalated` state, allowing escalation bypass
- **Spec violated:** Cross-module invariant leak between escalation ([SPEC.md](file:///tmp/repo/SPEC.md#L25)) and amend ([SPEC.md](file:///tmp/repo/SPEC.md#L33-L34)).
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L254-L270): `escalate` does not verify `cstate["active_request_id"] == rid`, so escalating a superseded `rev-1` sets `cstate["escalated"] = True` while leaving active `rev-2["status"] == "Approved"`.
  - [ledger.py](file:///tmp/repo/ledger.py#L327-L331) and [policy.py](file:///tmp/repo/policy.py#L60-L68): `amend` checks `new_cstate["escalated"]` ([ledger.py](file:///tmp/repo/ledger.py#L336)) but never checks `old_cstate["escalated"]`.
- **Minimal counterexample:**
  1. `create_request("rev-1", SHA_A, "claude")` → `create_request("rev-2", SHA_A, "claude")` → `record_review("rev-2", "codex", "Approved")`.
  2. `escalate("rev-1", "dispute")` → `SHA_A` is now `EscalationRequired` (`check_merge(SHA_A)` is `False`).
  3. `amend(SHA_A, SHA_B, "carry", verified_cmd_ok=True)` → **succeeds**, and `check_merge(SHA_B)` returns `(True, "Merge allowed by rev-2@amend:...")`.

### M3. Invalid `changed_paths` inputs raise `AttributeError` / `TypeError` instead of `LedgerError`
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L6) (Section 1: every invariant violation MUST raise `LedgerError(ValueError)`).
- **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L55-L56) calls `list(changed_paths)` without guarding non-iterables, and passes raw elements to [policy.py](file:///tmp/repo/policy.py#L20-L21) (`raw.strip()`) before `normalize_changed_paths` validates element types.
- **Minimal counterexample:** `create_request("rev-1", SHA_A, "claude", changed_paths=[123])` raises `AttributeError`; `changed_paths=123` raises `TypeError`.

### M4. Test suite misses reload, batch-resolve rollback, ambiguity, path-normalization, and reopen/unverified edge paths
- **Evidence:** [test_ledger.py](file:///tmp/repo/test_ledger.py#L32-L36), [test_ledger.py](file:///tmp/repo/test_ledger.py#L49-L52), [test_ledger.py](file:///tmp/repo/test_ledger.py#L78-L84), [test_ledger.py](file:///tmp/repo/test_ledger.py#L104-L114), [test_ledger.py](file:///tmp/repo/test_ledger.py#L134-L141), [test_ledger.py](file:///tmp/repo/test_ledger.py#L161-L175).
- **Gaps:** All 20 tests pass despite Blockers B1–B8 because `test_needs_revision_blocks_both_gates_in_memory` and `test_amend_carries_approval_and_blocks_chain_in_memory` never reload; `test_batch_happy_path_and_new_record_rollback` never tests `op="resolve"` rollback on existing records; `test_short_sha_lookup_works_for_unique_prefix` never tests prefix collisions; `test_tier1_same_provider_blocked_for_protected_path` only uses an already-normalized path; `test_reopen_once_grants_one_retry_then_escalates` never tests intervening `PendingUnverified`; and there are zero tests for `tier=True/False`, bare-string `required_unverified`, or `resolve_unverified` on superseded/escalated reviews.

---

## Minors

1. **Unbounded SHA length & short-SHA keys on creation** ([models.py](file:///tmp/repo/models.py#L24-L30), [ledger.py](file:///tmp/repo/ledger.py#L52)): `normalize_sha` checks `len(cleaned) >= 7` with no `<= 40` upper bound, and `create_request`/`amend` accept 7-char SHAs as canonical commit keys (which would diverge from a 40-char key for the same commit).
2. **`amend` target housekeeping** ([ledger.py](file:///tmp/repo/ledger.py#L335-L371)): if `new_commit_sha` already has an active `Pending` request, `amend` replaces `active_request_id` without marking that old `Pending` request `Superseded` (unlike `create_request`), and does not clear a stale `reopen_pending` flag on `new_commit_sha`. Also `new_rid = f"{old_rid}@amend:{new_sha[:12]}"` ([ledger.py](file:///tmp/repo/ledger.py#L339)) can collide if two amended targets share a 12-char prefix.
3. **Root-only path collapses to empty string** ([models.py](file:///tmp/repo/models.py#L33-L39)): `normalize_path("/")` or `normalize_path("///")` returns `""` instead of raising `LedgerError`.
4. **Shared `cstate["history"]` list on save-error rollback** ([storage.py](file:///tmp/repo/storage.py#L28), [ledger.py](file:///tmp/repo/ledger.py#L81), [ledger.py](file:///tmp/repo/ledger.py#L371)): if `self.store.save()` raises `OSError`, the failed `rid` stays appended to `cstate["history"]` in memory (resolved once `clone_state` uses `copy.deepcopy`).
5. **Unreachable guards in `check_merge`/`check_push`** ([ledger.py](file:///tmp/repo/ledger.py#L383-L384), [ledger.py](file:///tmp/repo/ledger.py#L398-L399)): `resolve_commit_sha` raises `LedgerError` for unknown commits before `if not cstate or not cstate.get("active_request_id")` can run under normal operation.

---

## Required-Unverified

1. **Unknown commit behavior in `check_merge`/`check_push`**: [SPEC.md](file:///tmp/repo/SPEC.md#L48-L49) requires raising `LedgerError` on ambiguous prefixes, but does not explicitly specify whether a valid, never-registered commit SHA should raise `LedgerError` (current behavior at [index.py](file:///tmp/repo/index.py#L45)) or return `(False, reason)` (as implied by the dead branches at [ledger.py](file:///tmp/repo/ledger.py#L383-L384) and [ledger.py](file:///tmp/repo/ledger.py#L398-L399)).
2. **`reopen_pending` / `revision_rounds` reset on `PendingUnverified → Approved` transition**: [SPEC.md](file:///tmp/repo/SPEC.md#L29) specifies that recording `PendingUnverified` must not clear the reopen restriction or reset `revision_rounds`. Once `resolve_unverified` clears the final item and transitions an active review to `Approved`, the spec does not explicitly state whether `reopen_pending` and `revision_rounds` should then reset if that commit is later superseded and rejected.
3. **Fan-out `amend` (`A → B` and `A → C`)**: [SPEC.md](file:///tmp/repo/SPEC.md#L37) defines the limit via `amend_depth <= 1` and chaining on `new_commit_sha`; whether amending the same source `old_commit_sha` to multiple distinct target commits should be permitted (current behavior) or limited to one total amend per source review is not explicitly stated.
4. **`required_unverified` paired with `verdict="NeedsRevision"`**: [SPEC.md](file:///tmp/repo/SPEC.md#L15-L21) and [SPEC.md](file:///tmp/repo/SPEC.md#L44-L47) do not specify whether `required_unverified` is allowed on `NeedsRevision` records or whether `resolve_unverified` should reject records whose status is not `PendingUnverified`.

---

## Notes

- **Scope discipline (Section 7 Non-Goals):** Per [SPEC.md](file:///tmp/repo/SPEC.md#L53-L57), multi-process/distributed file locking, SQL/remote database backends, and cryptographic signing / tamper-proof audit logs / multi-user RBAC were intentionally excluded from findings.
- **Verification:** Baseline suite (`python3 -m unittest -v test_ledger.py`) passed 20/20 tests. Every counterexample in Blockers B1–B8 and Majors M1–M3 was directly reproduced against the unmodified code using ephemeral temporary directories; no workspace files were modified.

Verdict: NEEDS_REVISION

