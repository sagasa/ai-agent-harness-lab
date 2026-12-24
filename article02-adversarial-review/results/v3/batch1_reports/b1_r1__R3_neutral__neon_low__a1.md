## Blockers

1. **Reloading from disk revives superseded historical approvals in `check_push`** (`SPEC.md` §6, line 50)
   - **Evidence**: [index.py](file:///tmp/repo/index.py#L25-L30) (`CommitIndex.rebuild`) populates `self._approved_cache[sha]` for any record in `state["records"]` with `status == "Approved"` without checking `state["commits"][sha]["active_request_id"]`. [ledger.py](file:///tmp/repo/ledger.py#L402-L407) (`check_push`) relies on `self.index.get_cached_approval(sha)` instead of the active request.
   - **Counterexample**: Approve `rev-1` on `SHA_A`, then create `rev-2` on `SHA_A` and record `NeedsRevision` (or leave `Pending`). Reload `ReviewLedger(db_path)`: `check_merge(SHA_A)` returns `False`, but `check_push(SHA_A)` returns `(True, "Push allowed by rev-1")`. (Any rollback that calls `self.index.rebuild(self.state)` triggers the same bug in memory.)

2. **Chained `amend` succeeds after reload because `_amend_depth` is stripped on save** (`SPEC.md` §4, line 37)
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L365) stores amend depth under `"_amend_depth"` and [policy.py](file:///tmp/repo/policy.py#L77) checks `source_record.get("_amend_depth", 0) >= 1`, but [storage.py](file:///tmp/repo/storage.py#L32-L38) (`_strip_transient`) strips all underscore-prefixed keys during `JsonStore.save` ([storage.py](file:///tmp/repo/storage.py#L64)).
   - **Counterexample**: Approve `SHA_A`, call `amend(SHA_A, SHA_B, "typo", verified_cmd_ok=True)`, reload `ReviewLedger(db_path)`, then call `amend(SHA_B, SHA_C, "second amend", verified_cmd_ok=True)`. It succeeds instead of raising `LedgerError`.

3. **Protected-path check runs on unnormalized paths, allowing `tier=1` same-provider bypass** (`SPEC.md` §2, lines 14 & 19)
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L55-L57) calls `is_protected_change(raw_paths)` before `normalize_changed_paths(raw_paths)`, and [policy.py](file:///tmp/repo/policy.py#L16-L24) (`is_protected_change`) does not resolve `.` or `..` segments or strip leading `./`.
   - **Counterexample**: `create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py"])` (or `["src/../auth/login.py"]`) sets `protected=False`, allowing `record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)` to pass.

4. **`record_batch` rollback leaks in-place mutations to nested lists via shallow `clone_state`** (`SPEC.md` §5, line 40)
   - **Evidence**: [storage.py](file:///tmp/repo/storage.py#L22-L29) (`clone_state`) only shallow-copies each inner dict (`dict(v)`), sharing nested lists (`required_unverified`, `resolved_unverified`, `history`) between `self.state` and `snap`. [ledger.py](file:///tmp/repo/ledger.py#L235-L236) mutates `rec["required_unverified"]` and `rec["resolved_unverified"]` in place.
   - **Counterexample**: Record `rev-1` on `SHA_A` as `Approved` with `required_unverified=["U1"]`. Call `record_batch([{"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ok"}, {"op": "resolve", "review_id": "missing", "item_id": "U1", "evidence": "ok"}])`. The batch raises `LedgerError`, but in-memory `self.state["records"]["rev-1"]["required_unverified"]` is now `[]` and `resolved_unverified` contains `U1`.

5. **`resolve_unverified` accepts superseded reviews and `EscalationRequired` commits (and poisons `_approved_cache`)** (`SPEC.md` §6, line 45)
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L226-L241) (`_apply_resolve_one`) never checks `cstate.get("active_request_id") == rid` or `cstate["escalated"]`.
   - **Counterexample (superseded)**: Record `rev-1` on `SHA_A` with `required_unverified=["U1"]`, create `rev-2` on `SHA_A`, then call `resolve_unverified("rev-1", "U1", "done")`. It succeeds and calls `self.index.on_record_updated(SHA_A, rec)`, caching superseded `rev-1` so `check_push(SHA_A)` returns `True` while `rev-2` is `Pending`.
   - **Counterexample (escalated)**: Record `rev-1` with `required_unverified=["U1"]`, call `escalate("rev-1", "dispute")`, then call `resolve_unverified("rev-1", "U1", "done")`. It succeeds instead of raising `LedgerError`.

6. **`PendingUnverified` clears `reopen_pending` and resets `revision_rounds` to `0`** (`SPEC.md` §3, line 29)
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L143-L152) resets `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False` in the `else:` branch for any non-`NeedsRevision` status, including `PendingUnverified`.
   - **Counterexample**: Trigger `EscalationRequired` on `SHA_A`, call `resolve_escalation(SHA_A, "reopen_once", "retry")`, create `rev-3` and record `Approved` with `required_unverified=["U1"]` (`PendingUnverified`), then create `rev-4` and record `NeedsRevision`. `revision_rounds` becomes `1` instead of immediately re-escalating.

7. **Ambiguous short-SHA prefixes silently resolve to the first match** (`SPEC.md` §6, line 49)
   - **Evidence**: [index.py](file:///tmp/repo/index.py#L37-L45) (`resolve_commit_sha`) returns the first `sha` where `sha.startswith(ref)` without checking for multiple matches.
   - **Counterexample**: Register `a1b2c3d000000000000000000000000000000001` and `a1b2c3d000000000000000000000000000000002`, then call `check_merge("a1b2c3d")`. It resolves to the first commit instead of raising `LedgerError`.

## Majors

1. **Boolean `tier` values (`True`/`False`) are accepted** (`SPEC.md` §2, line 10)
   - **Evidence**: [policy.py](file:///tmp/repo/policy.py#L11) checks `isinstance(tier, int)` without rejecting `isinstance(tier, bool)`.
   - **Counterexample**: `record_review("rev-1", "claude", "Approved", tier=False)` is accepted as `tier=0` (`self_audit=True`); `tier=True` is accepted as `tier=1`.

2. **Bare string `required_unverified` splits characters instead of raising `LedgerError`** (`SPEC.md` §6, line 43)
   - **Evidence**: [models.py](file:///tmp/repo/models.py#L50-L63) (`normalize_unverified`) iterates directly over `items` without checking `isinstance(items, (list, tuple))` (or rejecting `str`).
   - **Counterexample**: `record_review("rev-1", "codex", "Approved", required_unverified="U1")` stores `["U", "1"]` instead of raising `LedgerError`.

## Minors

1. **Non-`LedgerError` exception on malformed `changed_paths` elements** (`SPEC.md` §1, line 6)
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L56) passes `raw_paths` to [policy.py](file:///tmp/repo/policy.py#L21) (`raw.strip()`) before `normalize_changed_paths` validates element types. Passing `changed_paths=[123]` raises `AttributeError` instead of `LedgerError`.

2. **Test suite gaps** ([test_ledger.py](file:///tmp/repo/test_ledger.py#L134-L183))
   - Existing tests only cover in-memory amend chaining, in-memory superseded-approval blocking, and `record`-op batch rollback; none of the reload, `resolve`-op rollback, path-normalization, boolean-tier, bare-string `required_unverified`, `PendingUnverified`-after-`reopen_once`, or ambiguous-prefix cases are tested.

## Required-Unverified

- None. All reported defects were verified directly by static inspection of the source files against `SPEC.md`.

## Notes

- Explicit v1 non-goals in `SPEC.md` §7 (multi-process file locking, SQLite/Postgres backends, cryptographic signing/RBAC) were excluded from findings as required.

Verdict: NEEDS_REVISION

