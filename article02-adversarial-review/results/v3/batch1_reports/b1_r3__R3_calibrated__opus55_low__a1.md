The code fails the spec in several places. Every Blocker and Major below was reproduced with a scratch script in `/tmp/rv_scr/t.py`, outside the repo. No repo files were edited. I couldn't run the existing test file because pytest isn't installed.

## Blockers

1. **After a reload or any failed operation, `check_push` can pass on an old, replaced approval (§6, "evaluate only the active review").**
   - `index.py:25-30` `rebuild()` puts every `Approved` record into `_approved_cache`, including ones that are no longer active. `check_push` (`ledger.py:402`) reads only that cache and never checks `active_request_id`.
   - Every rollback path calls `rebuild` (for example `ledger.py:182`), so a single failed call is enough to trigger it, even without a reload.
   - Counterexample: `create_request('r1',A)` → `record_review('r1','y','Approved')` → `create_request('r2',A)`. In memory, merge and push are both False. After `ReviewLedger(p)`, merge is False but push is **True ("Push allowed by r1")**. A failed `record_review('r2','y','Bogus')` gives the same result with no reload.
   - So the two gates are not symmetric, which §1 requires.

2. **Chained amend works after a reload (§4.4).**
   - `storage.py:32-35` `_strip_transient` drops keys that start with `_`, so `_amend_depth` is never written to disk. On reload, `policy.py:77` reads it as 0.
   - Counterexample: approve A → `amend(A,B)` → `ReviewLedger(p).amend(B,C,'r',True)` succeeds and creates `r1@amend:bbbb…@amend:cccc…`. In memory the same call is correctly rejected.

3. **Protected-path check can be bypassed for tier 1 (§2).**
   - `is_protected_change` (`policy.py:16-24`) only strips leading `/` from the raw input. It doesn't resolve `.` or `..`.
   - `create_request` passes it the raw paths (`ledger.py:56`), not the normalized ones from `normalize_changed_paths`.
   - Counterexample: with `changed_paths=['docs/../security/k']` or `['./auth/k']`, a tier-1 same-provider review gets `Approved`.

4. **`record_batch` rollback leaves partial changes in memory (§5).**
   - `clone_state` (`storage.py:22-29`) copies only one level deep. Nested lists such as `required_unverified`, `resolved_unverified` and `history` are shared with the live state, and `_apply_resolve_one` changes them in place (`ledger.py:235-236`).
   - Counterexample: record r1 with unverified items `['i1','i2']`. Then run `record_batch([resolve r1/i1, record 'zz'])`. It raises, but memory still shows `required_unverified == ['i2']` and `resolved_unverified` containing i1. Disk is unchanged, so memory and disk now disagree.
   - The same sharing affects `cstate["history"].append` in `create_request` when `save` fails.

## Majors

5. **An ambiguous short SHA is not rejected (§6).** `index.py:42-44` returns the first match. With commits `abcdef1000…` and `abcdef1111…`, `check_merge('abcdef1')` returns a result instead of raising.
6. **`tier=True` is accepted (§2).** `policy.py:11` uses `isinstance(tier, int)`, and Python treats `bool` as an `int`. `record_review(..., tier=True)` stores tier 1.
7. **A bare string for `required_unverified` is split into characters (§6).** `models.py:50-63` has no `isinstance(items, str)` guard, so `'abc'` becomes `['a','b','c']`.
8. **`resolve_unverified` doesn't check that the review is active or that the commit isn't escalated (§6).** `ledger.py:226-241` has neither check.
   - On a superseded review, a resolve returns `Approved` and changes the old record. Through the rebuild bug in #1, that can feed a cached push approval.
   - On an escalated commit, the call succeeds and removes the item.
9. **A `PendingUnverified` result clears the reopen restriction (§3).** `ledger.py:150-152` resets `revision_rounds=0` and `reopen_pending=False` for any verdict other than `NeedsRevision`.
   - Counterexample: two `NeedsRevision` → `reopen_once` → r3 `PendingUnverified` → r4 `NeedsRevision`. The commit is **not** escalated (`rounds=1`), so it gets two fresh rejection rounds.

## Minors

- `amend` calls `_commit_entry(old_sha)` (`ledger.py:327`) before taking the snapshot, so a commit entry can be added outside the transaction (side effect of `setdefault`).
- `amend` overwrites the target commit's `active_request_id` without marking an existing `Pending` request there as `Superseded`, so a request can be left orphaned. The source review being escalated is not checked either.
- `escalate` (`ledger.py:254-275`) accepts a stale or superseded `review_id` and changes that old request's status.
- Some non-string inputs raise `TypeError` instead of `LedgerError` (§1 requires `LedgerError` for every violation). Examples: `required_unverified=5` or `changed_paths=5`, raised from the iteration in `models.py`.
- The tests miss every bug above: there is no reload-then-amend test, no `..` path test, no ambiguous-prefix test, no nested rollback test, and no reload test after a new request supersedes an approval.

## Required-Unverified

- What `accept_current` should do when the active request has no recorded review (for example, `escalate` called on a `Pending` request). The code raises; the spec doesn't say.
- Whether a path like `../security/x`, which escapes the repo root, should count as protected.
- Whether `escalate` should be limited to the active review only.

## Notes

- Multi-process locking, database backends and signing are listed as Non-Goals and are not flagged.
- Suggested fixes:
  - Make `check_push` use the same active-record lookup as `check_merge`, or rebuild the cache only from active records.
  - Save the amend depth under a key that doesn't start with `_`.
  - Use `copy.deepcopy` in `clone_state`.
  - Compute `protected` from the normalized paths.

Verdict: NEEDS_REVISION
