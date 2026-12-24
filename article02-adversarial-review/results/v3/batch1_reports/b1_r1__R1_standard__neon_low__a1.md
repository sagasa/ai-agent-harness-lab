The implementation is **not ready to merge**. While the baseline unit tests in [test_ledger.py](file:///tmp/repo/test_ledger.py) cover the happy paths, there are several specification violations and gate-bypass bugs across the modules.

## Blockers

1. **Historical superseded approvals bypass `check_push` after reload** — [index.py](file:///tmp/repo/index.py#L25-L30), [ledger.py](file:///tmp/repo/ledger.py#L395-L407)
   - `CommitIndex.rebuild` iterates over all `state["records"].values()` and caches any record with `status == "Approved"` and empty `required_unverified`, without checking whether it is the commit's `active_request_id`.
   - `check_push` trusts `self.index.get_cached_approval(sha)` instead of evaluating `cstate["active_request_id"]` like `check_merge` does. If a commit was previously `Approved` (`rev-1`), then superseded by a `Pending` or `NeedsRevision` request (`rev-2`), reloading `ReviewLedger(path)` from disk repopulates `_approved_cache[sha]` with `rev-1` and `check_push` erroneously allows the push.
   - **Fix**: Only cache the active non-escalated record in `CommitIndex.rebuild`, and have `check_push` evaluate `self.state["records"].get(cstate["active_request_id"])` symmetrically with `check_merge`.

2. **Chained amends are allowed after reloading from disk** — [storage.py](file:///tmp/repo/storage.py#L32-L38), [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77-L78)
   - Amend depth is stored under `"_amend_depth"`, but `JsonStore.save` calls `_strip_transient`, which strips all keys starting with `"_"`.
   - After reloading from disk, `source_rec.get("_amend_depth", 0)` evaluates to `0`, allowing chained amends (`amend_depth > 1`) in violation of Section 4.
   - **Fix**: Persist this field as `"amend_depth"` (without a leading underscore).

3. **Protected-path check runs on unnormalized paths, allowing `tier=1` bypass** — [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24)
   - `create_request` calls `is_protected_change(raw_paths)` before `normalize_changed_paths(raw_paths)`, and `is_protected_change` only strips leading `/` without resolving `.` or `..` segments or leading `./`.
   - Paths like `./security/policy.py` or `src/../auth/login.py` evaluate as `protected=False`, allowing `tier=1` same-provider reviews on protected paths. Additionally, non-string elements in `raw_paths` raise `AttributeError` instead of `LedgerError`.
   - **Fix**: Normalize paths first with `normalize_changed_paths` and run `is_protected_change` on the normalized paths.

4. **`PendingUnverified` clears `reopen_once` restriction and resets `revision_rounds`** — [ledger.py](file:///tmp/repo/ledger.py#L143-L153)
   - In `_apply_record_one`, any status other than `"NeedsRevision"`—including `"PendingUnverified"`—resets `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`.
   - This violates Section 3: after `reopen_once`, recording `PendingUnverified` and later superseding/rejecting it grants two fresh rejection rounds instead of re-escalating.
   - **Fix**: Only reset `revision_rounds` and `reopen_pending` when `status == "Approved"` (and when `resolve_unverified` transitions an active review to `"Approved"`).

5. **`clone_state` performs a shallow copy, breaking `record_batch` atomicity** — [storage.py](file:///tmp/repo/storage.py#L22-L29)
   - `clone_state` only copies top-level dicts (`dict(v)`), sharing nested lists/dicts such as `required_unverified`, `resolved_unverified`, `history`, and `changed_paths` by reference.
   - If an earlier `"resolve"` item in `record_batch` mutates `rec["required_unverified"]` / `rec["resolved_unverified"]` in place and a later item fails, rolling back `self.state = snap` leaves partial in-memory mutations intact (violating Section 5).
   - **Fix**: Use `copy.deepcopy(state)` in `clone_state`.

6. **`resolve_unverified` does not reject superseded reviews or escalated commits** — [ledger.py](file:///tmp/repo/ledger.py#L226-L241)
   - `_apply_resolve_one` never verifies that `rid == cstate["active_request_id"]` or that `not cstate["escalated"]` (violating Section 6).
   - Resolving a superseded `PendingUnverified` review also calls `self.index.on_record_updated`, which overwrites `_approved_cache[sha]` with the superseded record and can bypass `check_push`.
   - **Fix**: Reject non-active/superseded `review_id` and commits with `cstate["escalated"] == True` in `_apply_resolve_one`.

## Majors

1. **Boolean `tier` values (`True`/`False`) are accepted** — [policy.py](file:///tmp/repo/policy.py#L9-L13)
   - `isinstance(True, int)` is `True` in Python, so `tier=True` is accepted as `1` and `tier=False` as `0`, violating Section 2.
   - **Fix**: Reject booleans explicitly: `if isinstance(tier, bool) or not isinstance(tier, int) or tier not in (0, 1, 2):`.

2. **Ambiguous short-SHA prefix returns first match instead of raising `LedgerError`** — [index.py](file:///tmp/repo/index.py#L37-L45)
   - `resolve_commit_sha` returns the first `sha` matching `sha.startswith(ref)` rather than checking for multiple matches (violating Section 6).
   - **Fix**: Collect all matching SHAs and raise `LedgerError` if `len(matches) > 1`.

3. **Bare string accepted for `required_unverified`** — [models.py](file:///tmp/repo/models.py#L50-L63)
   - `normalize_unverified` iterates directly over `items` without rejecting `str` (or non-list/tuple iterables), so passing `"U1"` splits it into `["U", "1"]` instead of raising `LedgerError` (violating Section 6).
   - **Fix**: Require `isinstance(items, (list, tuple))` (when `items is not None`), raising `LedgerError` otherwise.

## Minors

1. **`normalize_sha` does not enforce maximum 40-character length** — [models.py](file:///tmp/repo/models.py#L24-L30)
   - Only `len(cleaned) < 7` is checked; strings longer than 40 hex characters are accepted.
2. **`escalate` does not check whether `review_id` is the active request** — [ledger.py](file:///tmp/repo/ledger.py#L254-L275)
   - Calling `escalate` with a stale/superseded `review_id` still escalates the commit.
3. **Missing regression tests in [test_ledger.py](file:///tmp/repo/test_ledger.py)**
   - Add tests covering: `check_push` after reload with superseded approvals, chained `amend` after reload, `./` and `..` protected-path normalization, `PendingUnverified` after `reopen_once`, `record_batch` rollback on `"resolve"` ops, `resolve_unverified` on superseded/escalated commits, boolean `tier`, ambiguous short-SHA prefixes, and bare-string `required_unverified`.

Verdict: NEEDS_REVISION

