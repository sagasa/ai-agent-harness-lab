The code is **not ready to merge**. I count 11 blockers. Most of them break rules the spec marks MUST, and `test_ledger.py` checks none of them. I couldn't run the tests (`pytest` isn't installed here), so everything below comes from reading the code against `SPEC.md`. The 20 existing tests only cover the basic successful paths.

## Blockers

1. **`True`/`False` are accepted as a tier** (`policy.py`, `validate_tier`). In Python `True` counts as the integer 1, so `isinstance(tier, int)` lets it through. `tier=True` is treated as tier 1, which breaks §2.

2. **Protected-path check works on raw paths** (`policy.py`, `is_protected_change`, called with `raw_paths` in `ledger.py` `create_request`). It only strips a leading `/`. So `./security/x`, `docs/../auth/x` and `a/../infra/y` all count as unprotected, and tier-1 same-provider review gets around the protection. The normalized paths from `normalize_changed_paths` are worked out but never used for this check.

3. **Amend depth is lost after reload** (`storage.py`, `_strip_transient`). It drops every key starting with `_` when saving, including `_amend_depth`. After `ReviewLedger(path)` the depth reads as 0, so chained amends work again, which §4.4 forbids.

4. **`check_push` can pass on an old, superseded approval after reload** (`index.py`, `rebuild`). The approval cache is filled from every record with status `Approved`, not just each commit's active review. If an approved review is later replaced by a new request, the old approval can be cached again after reload. That breaks §6.

5. **The two gates don't work the same way.** `check_merge` reads the active review from state, but `check_push` reads the index cache. The cache only stays correct if every code path updates it, and #4 shows one that doesn't. §1 and §6 require symmetric gates.

6. **Ambiguous short SHAs aren't rejected** (`index.py`, `resolve_commit_sha`). It returns the first matching prefix instead of raising `LedgerError` when more than one commit matches (§6).

7. **Rollback copies too little** (`storage.py`, `clone_state`). It copies one level deep, so nested lists like `required_unverified`, `resolved_unverified` and `history` are shared with the snapshot. When `_apply_resolve_one` changes them in place (`.remove()` / `.append()`), a failed batch can't undo the change. §5 requires full rollback in memory and on disk.

8. **`resolve_unverified` doesn't check the review's state** (`ledger.py`, `_apply_resolve_one`). It doesn't check that the review is the active one, that it isn't superseded, or that the commit isn't escalated. All three are MUST rules in §6.

9. **A bare string for `required_unverified` is split into characters** (`models.py`, `normalize_unverified`). `"abc"` becomes the items `a`, `b`, `c` instead of raising `LedgerError` (§6). `normalize_changed_paths` already guards against this; this function doesn't.

10. **A `PendingUnverified` verdict clears the single-reopen limit** (`ledger.py`, `_apply_record_one`, the `else:` branch). It resets `revision_rounds=0` and `reopen_pending=False` for any verdict that isn't `NeedsRevision`. That gives back two fresh rejection rounds, which §3 explicitly forbids.

11. **Amend doesn't move the target commit's active request out of the way** (`ledger.py`, `amend`). If `new_sha` already has an active `Pending` request, it is silently replaced without being marked `Superseded`. Separately, one approved review can be amended onto several different new commits, because the depth check only stops chains. §4 says "at most 1 amend per approved review".

## Majors

- **Missing tests for every blocker:** bool tier, `..`/`./` protected paths, chained amend after reload, superseded approval after reload, ambiguous prefix, batch rollback when a resolve fails, resolving an inactive or escalated review, bare-string unverified, and reopen followed by `PendingUnverified`.
- **`escalate`** accepts superseded or stale `review_id`s, and escalates a commit that's already escalated without complaint.
- **`create_request`** writes a commit entry into state before running its checks. It's rolled back, but the order is fragile and depends on `clone_state` being correct (see #7).
- **`amend`** runs its eligibility checks before taking the snapshot and calls `_commit_entry(old_sha)` outside the try block. That works today, but it's inconsistent with the other methods.

## Minors

- `normalize_path` keeps leading `../` (for example `../security/x`) instead of rejecting paths that leave the repository.
- The `assert source_rec is not None` in `amend` is skipped when Python runs with `-O`.
- `record_batch` rejects an empty list. The spec doesn't ask for that, but it's harmless.
- Requiring a non-empty unverified list for a `PendingUnverified` verdict isn't in the spec. It's reasonable, but it should be written down.
- `resolve_escalation` sets `revision_rounds = 1` and also uses `reopen_pending`, so the same thing is tracked twice.

Verdict: NEEDS_REVISION
