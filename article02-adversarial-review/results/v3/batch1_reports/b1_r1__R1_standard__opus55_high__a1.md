This isn't ready to merge. All 20 tests in `test_ledger.py` pass, but they miss most of what the spec requires. I wrote scratch scripts outside the repo (since deleted) and confirmed each Blocker below, including several ways to get past the gates. I didn't edit any files.

## Blockers

1. **A second amend is allowed after reloading from disk (§4.4).** `storage.py:101-107` (`_strip_transient`) drops every key starting with `_` when saving, and that includes `_amend_depth`. So after `ReviewLedger(path)` is reopened, `check_amend_eligibility` (`policy.py:283`) reads a depth of 0. Confirmed: A→B amend, reload, then B→C amend succeeds and `check_push(C)` returns True. The in-memory test passes only because nothing reloads in between.

2. **A failed `record_batch` leaves partial changes behind (§5).** `clone_state` (`storage.py:91-98`) only copies one level deep (`dict(v)`). Nested lists like `required_unverified`, `resolved_unverified` and `history` are shared between the snapshot and the live state. `_apply_resolve_one` changes those lists in place (`ledger.py:235-236`), so rolling back doesn't undo it. Confirmed: a batch of `[resolve U1, record "missing"]` fails, yet memory still shows `required_unverified == ['U2']` and U1 as resolved. `create_request`'s `history.append` leaks the same way if the save fails. The fix is `copy.deepcopy`.

3. **`check_push` can approve using an old, replaced approval, both after a reload and after any rollback (§6).** `CommitIndex.rebuild` (`index.py:169-174`) puts every Approved record into `_approved_cache`, whether or not it is the commit's active review. `check_push` (`ledger.py:402`) trusts that cache, while `check_merge` reads the active record. Every error path calls `index.rebuild`, so this also happens without a reload. Confirmed:
   - r1 Approved, then r2 NeedsRevision, then reload: `check_merge` is False but **`check_push` is True** ("allowed by r1").
   - r1 Approved, r2 Pending, then a rejected same-provider `record_review`: **`check_push` is True** in memory.
   
   This also breaks the requirement that the two gates behave the same. `check_push` should read the active record exactly as `check_merge` does.

4. **An ambiguous short SHA isn't rejected (§6).** `index.py:186-188` returns the first commit that matches instead of raising `LedgerError`. Confirmed with two commits that share the prefix `a1b2c3d`.

5. **Protected paths can be bypassed with `./` or `..` (§2).** `is_protected_change` (`policy.py:222-230`) checks the raw path and only strips a leading `/`. It ignores the normalized `norm_paths` that `create_request` already computes. Confirmed: `./security/x.py` and `src/../auth/x.py` both get through a tier=1 same-provider review, and `check_push` passes.

6. **`resolve_unverified` accepts reviews that aren't active, and commits that are escalated (§6).** `_apply_resolve_one` (`ledger.py:226-241`) checks neither. Combined with the cache problem, this gets past the push gate. Confirmed: r1 is PendingUnverified, r2 is created (Pending), then resolving U1 on r1 makes **`check_push` True**. Resolving on an escalated commit is also accepted.

7. **Recording PendingUnverified clears the reopen limit (§3).** In `_apply_record_one`, every verdict other than NeedsRevision resets `revision_rounds = 0` and `reopen_pending = False` (`ledger.py:150-152`). The spec explicitly forbids this. Confirmed: escalate, `reopen_once`, r3 PendingUnverified, then r4 NeedsRevision comes back as plain `NeedsRevision` with rounds = 1. That grants two fresh rejection rounds instead of one.

## Majors

1. **`tier=True` / `tier=False` are accepted (§2).** `validate_tier` (`policy.py:217`) uses `isinstance(tier, int)`, and `bool` counts as an `int`. Confirmed: `tier=True` is stored as tier 1. Add an explicit `isinstance(tier, bool)` rejection.
2. **A bare `str` for `required_unverified` is split into characters (§6).** `normalize_unverified` (`models.py:50-63`) has no check for `str`, unlike `normalize_changed_paths`. Confirmed: `"U1"` becomes `['U', '1']`.
3. **Amending onto a target commit that already has history leaves it inconsistent.** `amend` (`ledger.py:335-371`) overwrites `active_request_id` but leaves the target's existing Pending request as `Pending` instead of `Superseded` (confirmed), and it silently resets `revision_rounds`.
4. **`amend` doesn't check whether the source commit is escalated.** If the commit was escalated through `escalate()` on a non-active review id, the active Approved record is untouched and can still be carried over. Relatedly, `escalate` (`ledger.py:254`) doesn't require `review_id` to be the active request.

## Minors

1. **One approved review can be amended onto several new commits.** A→B and then A→C both succeed (confirmed). Whether "at most 1 amend per approved review" forbids this is ambiguous in the spec; it's worth deciding explicitly and adding a test.
2. **SHA validation is loose.** `normalize_sha` accepts any hex string of 7 or more characters, so `create_request` and `amend` can register prefixes or strings longer than 40 characters as commits. Requiring a full 40-character SHA when registering would prevent ambiguity later.
3. **Paths that leave the repo aren't rejected.** `normalize_path` keeps a leading `..` (for example `../security/x` stays as is), so paths outside the repo pass through unflagged.
4. **Small persistence gaps.** The directory isn't `fsync`ed after `os.replace`, and `load()` doesn't validate `version`.
5. **`escalate` loses the original verdict.** It overwrites the record's `status` with `EscalationRequired`, so later inspection can't see what the verdict was.
6. **The tests miss these cases.** There are no tests for: reload after an amend, reload after an approval was replaced, ambiguous prefixes, `./` or `..` protected paths, `bool` tiers, bare-`str` unverified items, rollback of a failed batch with a resolve op, resolving on a non-active review, or reopen followed by PendingUnverified. Each Blocker above should get a regression test.

Verdict: NEEDS_REVISION
