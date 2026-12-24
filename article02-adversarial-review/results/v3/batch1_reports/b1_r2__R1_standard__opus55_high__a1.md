This isn't ready to merge. All 20 tests in `test_ledger.py` pass, but they only check the normal, expected paths. I wrote a separate script to reproduce every issue below, and each one occurred as described. I didn't edit any files. My script left a `__pycache__` folder in the repo, and I deleted it.

## Blockers

1. **`check_push` can pass when `check_merge` fails (`ledger.py:402`, `index.py:25-30`).** `check_push` looks at a cache of approvals instead of the commit's current review. When that cache is rebuilt, it adds every approved record ever made, including old replaced ones, and never removes them. This breaks the spec's rule (§6) that both gates look only at the current review.
   - **After reload:** r1 Approved, then r2 NeedsRevision on the same commit. Merge is blocked but push is allowed ("Push allowed by r1").
   - **In memory, too:** every failed operation rebuilds the cache. So r1 Approved, r2 Pending, then any rejected call (e.g. `tier=7`) makes `check_push` return True.
2. **Ambiguous short SHAs aren't rejected (`index.py:42-44`).** `resolve_commit_sha` returns the first commit that starts with the prefix. With two commits starting `abcdef1…`, `check_merge("abcdef1")` returned True. The spec says this MUST raise `LedgerError`.
3. **Protected paths aren't normalized for the tier check (`policy.py:16-24`, `ledger.py:56`).** The `protected` flag is computed from the raw paths, not from `normalize_path`. So `./security/x.py` and `src/../auth/x.py` are treated as unprotected. A tier=1 review by the same provider then succeeds and passes both gates, which bypasses the protected-path rule (§2).
4. **Chained amends work after a reload (`ledger.py:140,365`, `storage.py:32-38`, `policy.py:77`).** The amend count is stored as `_amend_depth`, and the save step drops every key starting with `_`. After reloading, the count reads as 0. I amended A→B, reloaded, then amended B→C, and push was allowed. The spec (§4.4) says this MUST raise, specifically after reloading.
5. **A failed `record_batch` doesn't fully roll back (`storage.py:22-29`).** `clone_state` copies only one level deep, so nested lists like `required_unverified`, `resolved_unverified` and `history` are shared with the live state. In my test, a batch that cleared `U1` and then hit a bad item left the record as `PendingUnverified` with an empty `required_unverified`. That review can never be approved again (resolving `U1` now fails as "Unknown unverified item"). The next successful save writes this broken state to disk. This violates §5.
6. **`resolve_unverified` doesn't check that the review is current or that the commit isn't escalated (`ledger.py:226-241`).** In my test, r1 had an unresolved item and r2 was then created as the current request. Resolving r1's item marked r1 Approved and put it in the approval cache, so `check_push` passed while r2 was still Pending. It also accepted the call while the commit was in EscalationRequired. The spec (§6) says both MUST be rejected.
7. **After a reopen, an unverified approval grants two more rejection rounds (`ledger.py:150-152`).** Any verdict other than NeedsRevision resets `revision_rounds` to 0 and clears `reopen_pending`. So: reopen → a review approved with unverified items → new request → NeedsRevision did **not** escalate. That gives two fresh rounds, which §3 explicitly forbids.

## Majors

1. **`tier=True` / `tier=False` are accepted (`policy.py:11`).** In Python, `True` counts as an integer equal to 1, so it passes the check. `tier=True` became tier 1, and `tier=False` was recorded as a tier-0 self-audit. The spec says booleans MUST be rejected; the check needs `type(tier) is int`.
2. **A plain string for `required_unverified` is split into characters (`models.py:50-63`).** `"abc"` became `['a','b','c']`. The spec says this MUST raise. Other types such as sets, dicts and generators are also accepted, where the spec allows only lists and tuples.
3. **`create_request` and `amend` accept a 7-character prefix as the commit's ID (`models.py:24-30`).** `normalize_sha` accepts any hex string of 7 or more characters, so a short SHA gets stored as the commit key. Looking that commit up later by its full SHA fails with "Unknown commit reference".
4. **Escalating a Pending request can leave `accept_current` with nothing to accept (`ledger.py:296-299`).** If `escalate()` is called before any review is recorded, `accept_current` always fails. The only remaining way out is the single `reopen_once`.
5. **The tests miss every blocker above.** There are no tests for:
   - ambiguous prefixes
   - normalizing protected paths
   - boolean tiers
   - a plain string for unverified items
   - chained amends after a reload
   - batch rollback after a resolve, or rollback of nested data
   - resolving unverified items on a replaced or escalated review
   - reopen followed by an unverified approval
   - comparing merge and push after a reload with an old approval present

## Minors

1. Some bad input raises the wrong error type. For example, a list passed as `verdict` raises `TypeError`, but §1 says every violation raises `LedgerError`.
2. `escalate()` doesn't check that the review is the current one, and it can be called again on a commit that is already escalated.
3. `amend` replaces the target commit's current request without marking it as replaced, and it overwrites any existing review history on that commit.
4. An ID made by `amend` (`{rid}@amend:{sha12}`) can clash with an ID the user picks themselves.
5. `JsonStore.save` doesn't flush the folder to disk after the rename, so the file isn't fully crash-safe. `load` checks only the top-level keys, not what's inside them.
6. `create_request` handles `changed_paths` in a hard-to-follow way (`ledger.py:55-57`). It works out the `protected` flag and the normalized paths separately, which led directly to Blocker 3. Computing `protected` from the normalized paths would fix both.
7. The approval cache in `index.py` is the root of Blockers 1 and 6. Having `check_push` reuse `check_merge`'s check of the current review, then add the self-audit test, would make the two gates match by design.

Verdict: NEEDS_REVISION
