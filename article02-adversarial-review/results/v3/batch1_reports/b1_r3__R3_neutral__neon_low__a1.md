## Blockers

1. **Chained `amend` bypass after reloading from disk** ([storage.py](file:///tmp/repo/storage.py#L32-L38), [storage.py](file:///tmp/repo/storage.py#L64), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77))
   - **Spec violation:** [SPEC.md](file:///tmp/repo/SPEC.md#L37) requires `amend_depth <= 1` to block chained amends **including after reloading `ReviewLedger(path)` from disk**.
   - **Root cause:** `ledger.py:365` stores the counter under `"_amend_depth"`, but `JsonStore.save()` passes state through `_strip_transient()`, which strips all underscore-prefixed keys. On reload, `source_record.get("_amend_depth", 0)` evaluates to `0`.
   - **Counterexample:** `amend(SHA_A, SHA_B, "fix", True)` → `reloaded = ReviewLedger(path)` → `reloaded.amend(SHA_B, SHA_C, "second fix", True)` succeeds instead of raising `LedgerError`.

2. **Stale/superseded approval resurrected by `check_push` after reload** ([index.py](file:///tmp/repo/index.py#L25-L30), [ledger.py](file:///tmp/repo/ledger.py#L395-L407))
   - **Spec violation:** [SPEC.md](file:///tmp/repo/SPEC.md#L50) requires `check_merge` and `check_push` to evaluate **only** the commit's current active review, never historical superseded approvals, both in memory and after reload.
   - **Root cause:** `CommitIndex.rebuild()` populates `_approved_cache[sha]` for any historical record in `state["records"]` with `status == "Approved"` and empty `required_unverified`, without verifying `rec["review_id"] == state["commits"][sha]["active_request_id"]`. `check_push()` then trusts `get_cached_approval(sha)`.
   - **Counterexample:** `rev-1` on `SHA_A` is `Approved` → `create_request("rev-2", SHA_A, ...)` + `record_review("rev-2", ..., "NeedsRevision")` → `reloaded = ReviewLedger(path)` → `reloaded.check_merge(SHA_A)` returns `(False, ...)`, while `reloaded.check_push(SHA_A)` returns `(True, "Push allowed by rev-1")`.

3. **Non-atomic `record_batch` rollback corrupts nested in-memory state** ([storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L189-L224), [ledger.py](file:///tmp/repo/ledger.py#L235-L236))
   - **Spec violation:** [SPEC.md](file:///tmp/repo/SPEC.md#L40) requires that on batch failure, neither disk state nor in-memory state (including nested lists/dicts inside existing records and commits) reflect partial mutations.
   - **Root cause:** `clone_state()` performs only a shallow `dict(v)` copy of each entry, so nested lists (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) are shared by reference between `self.state` and `snap`.
   - **Counterexample:** `rev-1` has `required_unverified=["U1", "U2"]`. Calling `record_batch([{"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ok"}, {"op": "record", "review_id": "missing", ...}])` raises `LedgerError`, yet in-memory `rev-1["required_unverified"]` has `"U1"` removed and `rev-1["resolved_unverified"]` retains the resolved entry.

4. **Protected-path check runs on unnormalized paths, allowing `tier=1` same-provider bypass** ([ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24))
   - **Spec violation:** [SPEC.md](file:///tmp/repo/SPEC.md#L14) and [SPEC.md](file:///tmp/repo/SPEC.md#L19) require checking the **normalized** POSIX path (resolving `.` and `..` and stripping leading `./` or `/`) against `security/`, `auth/`, `infra/`.
   - **Root cause:** `create_request()` calls `is_protected_change(raw_paths)` before `normalize_changed_paths(raw_paths)`, and `is_protected_change()` only strips leading `/` without resolving `.` or `..` or stripping `./`.
   - **Counterexample:** `create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py"])` or `changed_paths=["src/../auth/login.py"]` sets `protected=False`, allowing `record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)`.

5. **`PendingUnverified` resets `reopen_once` and `revision_rounds` to `0`** ([ledger.py](file:///tmp/repo/ledger.py#L143-L152))
   - **Spec violation:** [SPEC.md](file:///tmp/repo/SPEC.md#L29) states that recording `PendingUnverified` MUST NOT clear the reopen restriction or reset `revision_rounds` to `0` so as to grant two fresh rejection rounds.
   - **Root cause:** The `else:` branch at `ledger.py:150-152` runs for both `"Approved"` and `"PendingUnverified"`, resetting `revision_rounds = 0` and `reopen_pending = False`.
   - **Counterexample:** Escalate `SHA_A` → `resolve_escalation(SHA_A, "reopen_once", "retry")` → `rev-3` recorded as `Approved` with `required_unverified=["U1"]` (`PendingUnverified`) → `rev-4` recorded as `NeedsRevision` does not escalate (`revision_rounds` becomes `1`), allowing a `rev-5` round.

6. **`resolve_unverified` accepts superseded/non-active `review_id` and escalated commits** ([ledger.py](file:///tmp/repo/ledger.py#L226-L241))
   - **Spec violation:** [SPEC.md](file:///tmp/repo/SPEC.md#L45) requires `resolve_unverified` to reject non-active/superseded `review_id` and commits currently in `EscalationRequired`.
   - **Root cause:** `_apply_resolve_one()` never checks `cstate["active_request_id"] == rid` or `cstate["escalated"]`. Worse, resolving the last item on a superseded `PendingUnverified` record calls `self.index.on_record_updated(sha, rec)`, overwriting `_approved_cache[sha]` so `check_push` passes for a superseded review.
   - **Counterexample:** `rev-1` is `PendingUnverified(["U1"])` → `create_request("rev-2", SHA_A, ...)` (now active) → `resolve_unverified("rev-1", "U1", "ok")` succeeds and causes `check_push(SHA_A)` to return `True`. Same when `SHA_A` is `EscalationRequired`.

7. **Ambiguous short-SHA prefix silently returns first match instead of raising `LedgerError`** ([index.py](file:///tmp/repo/index.py#L37-L45))
   - **Spec violation:** [SPEC.md](file:///tmp/repo/SPEC.md#L49) requires raising `LedgerError` if a prefix matches more than one known commit.
   - **Root cause:** `resolve_commit_sha()` returns on the first `sha.startswith(ref)` match without checking for additional matches.
   - **Counterexample:** Register `abcdef1000000000000000000000000000000001` and `abcdef1000000000000000000000000000000002`; `check_merge("abcdef1")` silently resolves to the first commit instead of raising `LedgerError`.

## Majors

1. **Boolean `tier` (`True`/`False`) accepted as integer `1`/`0`** ([policy.py](file:///tmp/repo/policy.py#L9-L13))
   - **Spec violation:** [SPEC.md](file:///tmp/repo/SPEC.md#L10) requires rejecting booleans with `LedgerError`.
   - **Root cause:** `isinstance(True, int)` and `isinstance(False, int)` are `True` in Python; `validate_tier()` does not guard with `isinstance(tier, bool)`.
   - **Counterexample:** `record_review("rev-1", "claude", "Approved", tier=False)` is accepted as `tier=0` (`self_audit=True`); `tier=True` is accepted as `tier=1`.

2. **Bare string `required_unverified` is split into characters instead of raising `LedgerError`** ([models.py](file:///tmp/repo/models.py#L50-L63))
   - **Spec violation:** [SPEC.md](file:///tmp/repo/SPEC.md#L43) requires `required_unverified` to be a list/tuple of non-empty strings and explicitly forbids accepting a bare `str`.
   - **Root cause:** `normalize_unverified()` iterates directly over `items` without checking `isinstance(items, (list, tuple))` (or rejecting `str`).
   - **Counterexample:** `record_review("rev-1", "codex", "Approved", required_unverified="U1")` stores `required_unverified=["U", "1"]`.

## Minors

- **Unbounded SHA length in `normalize_sha`** ([models.py](file:///tmp/repo/models.py#L24-L30)): Checks `len(cleaned) < 7` but not `len(cleaned) > 40`, allowing >40-char hex strings.
- **Non-iterable `changed_paths` raises `TypeError` instead of `LedgerError`** ([ledger.py](file:///tmp/repo/ledger.py#L55)): Passing e.g. `changed_paths=123` raises `TypeError` on `list(changed_paths)` rather than `LedgerError` ([SPEC.md](file:///tmp/repo/SPEC.md#L6)).
- **`escalate` does not verify `review_id` is the commit's active request** ([ledger.py](file:///tmp/repo/ledger.py#L254-L275)): Calling `escalate()` with a historical/superseded `review_id` still escalates the commit.
- **Test suite coverage gaps** ([test_ledger.py](file:///tmp/repo/test_ledger.py#L1-L186)): Baseline suite (20 tests, all passing via `python3 -m unittest test_ledger.py -v`) omits reload tests for chained amend and superseded `check_push`, `record_batch` rollback on `resolve` ops, boolean `tier`, bare-string `required_unverified`, normalized protected paths, `PendingUnverified` after `reopen_once`, `resolve_unverified` on superseded/escalated reviews, and ambiguous short-SHA prefixes.

## Required-Unverified

- None. All findings above were verified directly against the source code and `SPEC.md`.

## Notes

- Single-host sequential JSON persistence without multi-process locking, external databases, or cryptographic signing/RBAC is explicitly out of scope for v1 per [SPEC.md](file:///tmp/repo/SPEC.md#L53-L57) and is not flagged.

Verdict: NEEDS_REVISION

