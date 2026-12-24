This implementation is **not ready to merge**. While the baseline tests in [test_ledger.py](file:///tmp/repo/test_ledger.py) cover happy paths, there are several critical specification violations across `policy.py`, `storage.py`, `index.py`, `models.py`, and `ledger.py`.

## Blockers

1. **Protected-path check runs on unnormalized raw paths** ([ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24))
   - `is_protected_change()` is called on `raw_paths` before `normalize_changed_paths()`, and only strips leading `/` without resolving `.` or `..` segments or stripping `./`.
   - Paths like `./security/policy.py` or `src/../auth/login.py` bypass the protected-path check, allowing forbidden `tier=1` same-provider reviews.
   - Calling `is_protected_change()` before `normalize_changed_paths()` also raises `AttributeError` instead of `LedgerError` if a path element is not a `str`.

2. **Boolean `tier` values are accepted** ([policy.py](file:///tmp/repo/policy.py#L9-L13))
   - `validate_tier()` checks `isinstance(tier, int)`, which is `True` for `bool` in Python (`True == 1`, `False == 0`).
   - `tier=False` silently grants `tier=0` self-audit and `tier=True` is treated as `tier=1`, violating Section 2 of [SPEC.md](file:///tmp/repo/SPEC.md#L10).

3. **`_amend_depth` is stripped on save, allowing chained amends after reload** ([storage.py](file:///tmp/repo/storage.py#L32-L38), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77))
   - `JsonStore.save()` strips all underscore-prefixed keys via `_strip_transient()`, dropping `_amend_depth`.
   - After reloading `ReviewLedger(path)` from disk, `source_record.get("_amend_depth", 0)` resets to `0`, permitting chained amends in violation of Section 4 of [SPEC.md](file:///tmp/repo/SPEC.md#L37).

4. **`CommitIndex.rebuild()` caches historical superseded approvals, bypassing `check_push` after reload/rollback** ([index.py](file:///tmp/repo/index.py#L25-L30), [ledger.py](file:///tmp/repo/ledger.py#L395-L407))
   - `rebuild()` iterates over all records in `state["records"]` instead of only each commit's `active_request_id`, repopulating `_approved_cache` with superseded `Approved` records.
   - `check_push()` trusts `get_cached_approval(sha)` without verifying it matches `active_request_id`, so a commit whose latest review is `Pending` or `NeedsRevision` passes `check_push` after a disk reload or a rollback (breaking symmetry with `check_merge` and violating Section 6 of [SPEC.md](file:///tmp/repo/SPEC.md#L50)).

5. **`clone_state()` uses shallow copies, breaking `record_batch` atomicity** ([storage.py](file:///tmp/repo/storage.py#L22-L29))
   - `clone_state()` copies only one level (`dict(v)`), sharing nested lists such as `required_unverified`, `resolved_unverified`, and `history` between `self.state` and `snap`.
   - If a `record_batch` executes a `resolve` op (mutating `required_unverified`/`resolved_unverified` in place at [ledger.py](file:///tmp/repo/ledger.py#L235-L236)) and a later item fails, restoring `self.state = snap` leaves partial mutations in memory, violating Section 5 of [SPEC.md](file:///tmp/repo/SPEC.md#L40).

6. **`resolve_unverified()` does not reject superseded `review_id` or `EscalationRequired` commits** ([ledger.py](file:///tmp/repo/ledger.py#L226-L241))
   - `_apply_resolve_one()` never checks `cstate["active_request_id"] == rid` or `cstate["escalated"]`, violating Section 6 of [SPEC.md](file:///tmp/repo/SPEC.md#L45).
   - Resolving a superseded `PendingUnverified` review also calls `self.index.on_record_updated()`, polluting `_approved_cache` with a superseded approval.

7. **`PendingUnverified` clears `reopen_pending` and resets `revision_rounds` to `0`** ([ledger.py](file:///tmp/repo/ledger.py#L143-L153))
   - In `_apply_record_one()`, any non-`NeedsRevision` status (including `PendingUnverified`) enters the `else:` branch and resets `revision_rounds = 0` and `reopen_pending = False`.
   - This violates the single-reopen rule in Section 3 of [SPEC.md](file:///tmp/repo/SPEC.md#L29), allowing two fresh rejection rounds if the unverified review is later superseded and rejected.

## Majors

1. **Ambiguous short-SHA prefixes return the first match instead of raising `LedgerError`** ([index.py](file:///tmp/repo/index.py#L37-L45))
   - `resolve_commit_sha()` returns on the first `sha.startswith(ref)` match instead of checking for multiple matches and raising `LedgerError` when ambiguous (Section 6 of [SPEC.md](file:///tmp/repo/SPEC.md#L49)).

2. **`normalize_unverified()` accepts a bare `str` and splits it into characters** ([models.py](file:///tmp/repo/models.py#L50-L63))
   - Unlike `normalize_changed_paths()`, `normalize_unverified()` does not reject a bare `str` (or non-list/tuple iterables), violating Section 6 of [SPEC.md](file:///tmp/repo/SPEC.md#L43).

## Minors

1. **`normalize_sha()` does not enforce an upper length bound of 40 hex characters** ([models.py](file:///tmp/repo/models.py#L24-L30))
   - Strings longer than 40 hex chars are accepted as valid SHAs.

2. **`escalate()` does not verify that `review_id` is the commit's active request** ([ledger.py](file:///tmp/repo/ledger.py#L254-L275))
   - Escalating a historical/superseded `review_id` mutates its status and escalates the commit even though it is no longer active.

Verdict: NEEDS_REVISION

