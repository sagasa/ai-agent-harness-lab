I ran a script against all five modules to reproduce each finding below. Every finding marked **[repro]** behaved as described. The existing suite passes (20/20 via `unittest`), but it never tests reload after amend, reload after supersede, ambiguous prefixes, `..` paths, bool tiers, rollback of nested lists, resolving on superseded reviews, or a `PendingUnverified` review during a reopen.

## Blockers

1. **Chained amend is allowed after reload (§4.4).** The amend counter is stored as `_amend_depth` (`ledger.py:140`, `ledger.py:365`). The save step drops every key starting with `_` (`storage.py:32-38`), so the counter is never written to disk. After a reload, `policy.py:77` reads it as 0.
   **[repro]** `create_request('r1',A,'x')` → `record_review('r1','y','Approved')` → `amend(A,B,'r',True)` → `ReviewLedger(p).amend(B,C,'r',True)` succeeds and returns `r1@amend:bbbb…@amend:cccc…`.

2. **`check_push` approves using a superseded approval after reload, or after any failed operation (§6).** `CommitIndex.rebuild` (`index.py:25-30`) caches *every* Approved record for a commit, whether or not it is the active one. `check_push` (`ledger.py:402-407`) reads that cache and never checks `active_request_id`. Every failed operation calls `rebuild` in its error handler, so the stale approval comes back in memory too.
   **[repro]** approve r1 on A, then `create_request('r2',A,'x')`. In memory, `check_push(A)` gives False. After `ReviewLedger(p)` it gives `(True,'Push allowed by r1')`. It also gives True in memory after a failed duplicate `create_request('r2',…)`.

3. **An ambiguous short SHA resolves to the first match instead of raising (§6).** `index.py:42-44` returns the first commit that starts with the prefix.
   **[repro]** Register `abcdef1000…` and `abcdef1fff…`. `check_merge('abcdef1')` returns a result instead of raising `LedgerError`.

4. **Protected-path check can be bypassed (§2).** `is_protected_change` (`policy.py:16-24`) uses the raw string and never resolves `.` or `..`. `ledger.py:55-56` stores that result as `protected`.
   **[repro]** With `changed_paths=['docs/../security/k.py']` (or `['./auth/a']`), a tier=1 same-provider review returns `Approved`.

5. **`tier=True` is accepted as tier 1 (§2).** `policy.py:11` uses `isinstance(tier, int)`, and `bool` is a subclass of `int`.
   **[repro]** `record_review(..., tier=True)` stores `tier: 1`.

6. **A failed batch leaves partial changes in memory (§5).** `clone_state` (`storage.py:22-29`) only copies one level deep. Nested lists such as `required_unverified`, `resolved_unverified` and `history` are shared with the live state. `_apply_resolve_one` changes them in place (`ledger.py:235-236`).
   **[repro]** A record has unverified items `['a','b']`. Run `record_batch([{resolve a}, {'op':'bogus'}])`: it raises, but the record still shows `['b']` with item `a` marked resolved. `create_request` has the same problem: a failed request still leaves its id in `history`.

7. **Resolving an item works on superseded reviews and during escalation, and unlocks push (§6).** `_apply_resolve_one` (`ledger.py:226-241`) never checks that the review is active or that the commit is not escalated. It then puts the old record into the approval cache (`ledger.py:240`).
   **[repro]** r1 is Approved with item `['i']`, then r2 supersedes it. `resolve_unverified('r1','i','e')` returns `Approved`. `check_push(A)` gives `(True,'Push allowed by r1')` while `check_merge(A)` gives False. The two gates disagree, and push lets through an unreviewed active request.

8. **A bare string for `required_unverified` is split into characters (§6).** `models.py:50-63` has no `str` guard.
   **[repro]** `required_unverified='ab'` becomes `['a','b']`.

9. **A `PendingUnverified` review clears the reopen restriction (§3).** In `ledger.py:150-152`, any verdict other than NeedsRevision sets `revision_rounds=0` and `reopen_pending=False`.
   **[repro]** Escalate, run `reopen_once`, record `PendingUnverified`, then supersede and record `NeedsRevision`. The commit is not escalated; the result is `revision_rounds 0, reopen_pending False`, which is two fresh rejection rounds.

## Majors

10. **`check_merge` and `check_push` use different sources (§1, §6).** `check_merge` reads the active record (`ledger.py:380-393`). `check_push` reads the cache (`ledger.py:402`). This difference is what makes #2 and #7 possible.

11. **`amend` overwrites a target commit's existing review state.** `ledger.py:335-371` replaces the target's `active_request_id` without marking its Pending request Superseded. It also ignores the target's existing NeedsRevision or other state and resets `revision_rounds`.
    **[repro]** B has a NeedsRevision review. After `amend(A,B,…)`, `check_merge(B)` gives True, and request `rb` still shows `NeedsRevision`.

12. **`escalate` accepts stale or superseded review ids.** `ledger.py:254-275` only checks that the id exists.
    **[repro]** `escalate('r1','why')` after r2 has superseded r1 escalates the commit. It also overwrites the old request's status and re-escalates commits that are already escalated.

13. **Commit SHA format is not validated.** `normalize_sha` (`models.py:24-30`) has a minimum length but no maximum. `create_request` accepts 7-character prefixes and SHAs over 40 characters as commit ids.
    **[repro]** `'1234567'` and a 41-character SHA are both stored. Prefix commits make ambiguity (#3) worse and break the "full 40-char SHA" contract.

14. **Some invalid inputs raise `TypeError` instead of `LedgerError` (§1).** `verdict not in frozenset` raises `TypeError` for unhashable values (`ledger.py:100`).
    **[repro]** `record_review('r1','y',['x'])` raises `TypeError`. Paths like `changed_paths=[1]` also reach `raw.strip()` in `policy.py:21` and raise `AttributeError`.

15. **`normalize_path` does not keep paths inside the repo.** `'../security/x'` is stored as-is (`models.py:33-39`). A path that escapes the repo should be rejected, and `..`-prefixed variants should not slip past the protected-path check.

## Minors

16. **`amend` mutates state outside its snapshot.** `amend` calls `_commit_entry(old_sha)` before taking the snapshot (`ledger.py:327`), so a commit entry can be created outside the transaction. `_apply_record_one` and `resolve_escalation` do the same.
17. **No `fsync` after replace.** `JsonStore.save` doesn't fsync the parent directory after `os.replace` (`storage.py:62-75`), so the rename may not survive a crash.
18. **Load doesn't validate nested data.** `JsonStore.load` only checks the shape of the top-level mappings. Malformed records then cause `KeyError` or `TypeError` later instead of `LedgerError`.
19. **`rebuild` can cache `None` as a key.** It may store `_approved_cache[None]` for records without a `commit_sha` (`index.py:28-30`).
20. **Case-sensitive prefix match.** The protected-prefix check is case-sensitive (`SECURITY/x` is not protected). This is worth noting for case-insensitive filesystems.
21. **`reopen_once` sets `revision_rounds=1`.** `ledger.py:293` does this, and the separate `reopen_pending` flag carries the real rule. The two can drift apart, as #9 shows.
22. **`record_batch` doesn't check item field types.** It accepts any dict keys, for example `tier` passed as a string, and only fails deeper in.
23. **Test gaps.** None of the bypasses above (#1–#9, #11–#13) has a regression test.

Verdict: NEEDS_REVISION
