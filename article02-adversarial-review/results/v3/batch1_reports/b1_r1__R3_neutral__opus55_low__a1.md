I found 10 violations and confirmed every one by running it. All 20 tests in `test_ledger.py` pass (`python3 -m unittest`), but none of them covers the failing cases below. I did not edit any files.

## Blockers

1. **`tier=True` is accepted as tier 1.** In `policy.py:11`, the check `isinstance(tier, int)` lets booleans through, and `True in (0,1,2)` is true. This breaks the spec at §2 line 10.
   - Repro: `record_review("r1","x","Approved",tier=True)` succeeds and stores `tier=1`.

2. **Protected-path check skips path normalization, so tier‑1 same-provider review can bypass it.** `policy.py:21` only strips and replaces slashes on the raw path; it never resolves `.` or `..`. `ledger.py:56` passes the raw paths, not the already-normalized `norm_paths` from line 57. This breaks §2 lines 14 and 19.
   - Repro: `create_request("r1",A,"x",["docs/../security/k"])`, then `record_review("r1","x","Approved",tier=1)` returns `Approved`. The path `./auth/x` gets the same result.

3. **The one-amend limit is lost after reloading from disk.** The amend depth is stored as `_amend_depth` (`ledger.py:140,365`). `storage.py:35` drops every key starting with `_` when saving. After a reload, `policy.py:77` reads the depth as 0. This breaks §4.4, which explicitly says the limit must hold after a reload.
   - Repro: approve A, `amend(A,B)`, reload with `ReviewLedger(path)`, then `amend(B,C,"r",True)` succeeds with depth 1.

4. **`check_push` can pass on an old, superseded approval after a reload.** `index.py:36-41` rebuilds the push cache from every Approved record, not only each commit's active one, and `check_push` trusts that cache (`ledger.py:402`). In memory, the new request clears the cache entry; after a reload, the old approval comes back. The two gates also disagree. This breaks §6 line 50.
   - Repro: r1 approved for A, then `create_request("r2",A,…)`. In memory `check_push` is False. After reload `check_push(A)` is **True** ("allowed by r1"), while `check_merge(A)` is False.

5. **An ambiguous short SHA is not rejected.** `index.py:42-44` returns the first commit whose SHA starts with the prefix. This breaks §6 line 49.
   - Repro: two commits starting with `abcdef1`; `check_merge("abcdef1")` returns a result instead of raising `LedgerError`.

6. **A failed batch leaves partial changes in memory.** The snapshot copy in `storage.py:26-28` copies only the top level, so nested lists like `required_unverified`, `resolved_unverified` and `history` are shared with the live state. The in-place edits at `ledger.py:235-236` therefore survive the rollback. This breaks §5.
   - Repro: a review with unverified items `["i1","i2"]`, then `record_batch([{resolve i1}, {"op":"bogus"}])`. It raises, but memory still shows `['i2']`, and the next save writes that to disk.

7. **`resolve_unverified` accepts superseded reviews and escalated commits.** `ledger.py:226-241` has no check that the review is the commit's active one, and no check for escalation. This breaks §6 line 45.
   - Repro: r1 is PendingUnverified, then `create_request("r2",A)`. `resolve_unverified("r1","i1","e")` succeeds and sets r1 to `Approved`. Combined with blocker 4, a reload then lets `check_push` pass on r1.

8. **A bare string for `required_unverified` is split into characters.** `models.py:50-58` has no check for a plain `str`. This breaks §6 line 43.
   - Repro: `record_review(..., "Approved", "abc")` stores `['a','b','c']`.

9. **A `PendingUnverified` verdict cancels the reopen restriction.** `ledger.py:150-152` resets `revision_rounds` to 0 and clears `reopen_pending` for any verdict other than NeedsRevision. This breaks §3 line 29.
   - Repro: two NeedsRevision verdicts escalate the commit, then `reopen_once`. Record r3 as PendingUnverified, open r4, record NeedsRevision. The commit is **not** escalated again, and one more rejection round is available.

## Majors

1. **The same approval can be amended onto several commits.** The depth is only ever written on the new record; the source record is never marked as used (`ledger.py:339-365`).
   - Repro: `amend(A,B)` and then `amend(A,C)` both succeed. §4.4 says "at most 1 amend per approved review", so this is a likely violation.

2. **`amend` silently overwrites the target commit's active request.** `ledger.py:369` replaces `active_request_id` on the new commit without marking an existing Pending request there as `Superseded`. That leaves an orphaned Pending request, and an existing review on the target is discarded.

3. **Some invalid inputs raise the wrong error type, against §1 line 6 ("every invariant violation MUST raise `LedgerError`").**
   - An unhashable verdict at `ledger.py:100` raises `TypeError`.
   - A non-string entry in `changed_paths` raises `AttributeError` at `policy.py:21`, before normalization runs.
   - A non-iterable `changed_paths` raises `TypeError` at `ledger.py:55`.

## Minors

- `escalate` (`ledger.py:254`) accepts a stale or superseded `review_id` and escalates the commit anyway.
- `amend` reads the commit entry via `_commit_entry` (`ledger.py:327`) outside its try/rollback block. That works today only because `old_sha` must already exist.
- `storage.load` (`storage.py:56-59`) does not check the structure inside each record or commit. A corrupt file can cause a `KeyError` later instead of a `LedgerError`.
- `normalize_path` keeps a leading `../`, so `../security/x` counts as unprotected. The spec does not say what to do with paths that escape the repository.

## Required-Unverified

- The spec doesn't say whether `accept_current` should work on an escalated commit whose active request has no recorded verdict yet (for example, after a manual `escalate` on a Pending request). The code raises an error (`ledger.py:298`).
- The spec doesn't say whether `create_request` should supersede an active request that is `PendingUnverified` or `Approved`. The code only marks `Pending` requests as `Superseded`, though the new request does become the active one.
- The spec doesn't say whether `self_audit` should carry over to an amended record. The code hardcodes `False` (`ledger.py:358`); this is harmless today because amending a self-audit approval is already rejected.

## Notes

- The out-of-scope items in §7 (cross-host locking, database backends, signing) are not flagged.
- The suite covers none of the failing cases: reloading in the amend, push and superseded-approval paths; ambiguous prefixes; batch rollback of nested data; bool tier; `..` paths; or bare-string `required_unverified`.
- The repro script is at `/tmp/aud/p.py`.

Verdict: NEEDS_REVISION
