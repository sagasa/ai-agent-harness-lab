# Adversarial review: review_ledger_v2

I edited no files. All 20 tests in the existing suite pass, but they miss every problem below. I confirmed each Blocker and Major with a repro script (`/tmp/rv/r.py`) against the code in this directory.

## Blockers

1. **`tier=True` / `tier=False` are accepted.** `policy.py:11` checks `isinstance(tier, int)`. `bool` is a subclass of `int`, and `True in (0,1,2)` is true, so the check passes.
   - Repro: `record_review("r","y","Approved",tier=True)` returns `tier: 1`.
   - Spec §2 says booleans must raise `LedgerError`.

2. **Protected-path check can be bypassed with `..` or a leading `./`.** `policy.py:21-23` checks the *raw* path and only strips a leading `/`. `ledger.py:56` computes `protected` from the raw paths before normalizing them.
   - Repro: `create_request("r",A,"x",["docs/../security/k"])`, then a same-provider `record_review(..., tier=1)` returns `Approved`.
   - `["./auth/k"]` also returns `Approved`.

3. **Chained amend works after reloading from disk.** The depth counter is stored as `_amend_depth` (`ledger.py:140, 365`). `storage.py:32-38` (`_strip_transient`) removes every key starting with `_` on save. After reload, `policy.py:77` sees depth 0.
   - Repro: approve A, `amend(A,B,...)`, reload `ReviewLedger(path)`, then `amend(B,C,"m",True)` succeeds and returns `r@amend:bbbb…@amend:cccc…`.
   - This violates §4.4.

4. **`check_push` passes on a superseded approval after reload.** `index.py:24-30` (`rebuild`) puts *any* record that is `Approved` with no open items into the cache, whether or not it is the active one. `check_push` (`ledger.py:402`) then trusts that cache.
   - Repro: approve r1 on A, `create_request("r2",A,...)`, reload. `check_push(A)` returns `(True, "Push allowed by r1")`, while `check_merge(A)` returns False. In memory before the reload, `check_push` correctly returns False.
   - This breaks §6 (only the active review counts, in memory and after reload) and the merge/push symmetry.

5. **An ambiguous short SHA silently resolves to the first match.** `index.py:42-44` returns the first commit whose SHA starts with the prefix and never checks for a second match.
   - Repro: create commits `abcdef0111…` and `abcdef0222…`. `check_merge("abcdef0")` returns a result instead of raising `LedgerError`.

6. **A bare `str` for `required_unverified` is split into characters.** `models.py:50-63` has no `isinstance(items, str)` guard.
   - Repro: `required_unverified="abc"` gives `['a','b','c']`. §6 requires a `LedgerError`.

7. **`record_batch` rollback does not restore nested lists, and nor do the other rollbacks.** `storage.py:22-29` (`clone_state`) copies only one level deep. The lists `required_unverified`, `resolved_unverified` and `history` are shared between the snapshot and live state.
   - Batch repro: `record_batch([{op:"resolve",...,"item_id":"i1"}, {op:"bogus"}])` raises. Afterwards memory still shows `required_unverified=[]` and `resolved_unverified=[{i1,…}]`. This violates §5.
   - Same cause, other path: if `save` fails inside `create_request`, `history` stays as `['r1','r2']` (`ledger.py:81`).

8. **`resolve_unverified` skips the active-review and escalation checks.** `ledger.py:226-241` only looks up the record.
   - Repro: r1 is Approved with item `i1`. Create r2 (r1 is no longer active), then `escalate("r2",…)`. `resolve_unverified("r1","i1","e")` succeeds and sets r1 to `Approved`.
   - §6 requires rejecting both cases.

9. **A `PendingUnverified` round clears the reopen restriction.** `ledger.py:150-152` resets `revision_rounds=0` and `reopen_pending=False` for every non-`NeedsRevision` result, including `PendingUnverified`.
   - Repro: two NeedsRevision rounds, `reopen_once`, then an Approved review with items (which becomes PendingUnverified). Then supersede it and record NeedsRevision.
   - Result: the commit is *not* escalated (`revision_rounds=1, escalated=False`) and a further request is allowed. §3 explicitly forbids this.

## Majors

10. **A non-string changed path raises `AttributeError`, not `LedgerError`.** `policy.py:21` calls `raw.strip()` before `normalize_path` validates the type.
    - Repro: `create_request(..., [123])`. §1 says every invariant violation must raise `LedgerError`.
    - A non-iterable `changed_paths` or `required_unverified` (e.g. `5`) would raise `TypeError` for the same reason (not run).

11. **`escalate` accepts stale or superseded review IDs.** `ledger.py:254-271` never checks that the ID is the commit's active request.
    - Repro: create r1, then r2. `escalate("r1","z")` escalates the commit.
    - It also overwrites an existing record's status with `EscalationRequired`, a status no verdict path produces.

12. **`amend` can silently take over the target commit.** If `new_sha` already has an active request (`ledger.py:369`), the amend replaces it without marking the old request `Superseded`. The old request is left orphaned as `Pending`, and the target commit's existing NeedsRevision/`revision_rounds` history is effectively overwritten by a carried approval.

13. **Approvals carried by `amend` lose `self_audit` and `human_override` information.** `ledger.py:358-359` hard-codes both to False. That is safe today only because `check_amend_eligibility` runs first. Combined with finding 3, the depth guard that is supposed to back this up does not survive a reload.

14. **`amend` changes state before taking its snapshot.** `ledger.py:327` calls `_commit_entry(old_sha)` (a `setdefault`, which writes) before `snap` exists. A failed eligibility check can leave a commit entry in memory that is never saved.

## Minors

15. `normalize_sha` (`models.py:24-30`) accepts strings longer than 40 characters and accepts 7-char prefixes as *commit IDs* in `create_request`. A short ID stored as a commit makes later prefix lookups ambiguous or wrong.
16. `normalize_path` (`models.py:33-39`) lets `..` climb out of the repository (`../x` stays `../x`), and normalizes `"."` to `"."`. There is no check that the path stays inside the repo.
17. `JsonStore.save` does not fsync the parent directory after `os.replace`, so the rename may not survive power loss. `load` checks only the top-level mappings, so malformed records cause `KeyError`/`TypeError` later instead of `LedgerError`.
18. `index._approved_cache` holds references into live state dicts. Correctness depends on every caller remembering to call `rebuild` after a rollback, which is fragile, and the cache is the root of finding 4. `check_push` should evaluate the active record the same way `check_merge` does.
19. The `independent_session` default in `record_batch` uses `item.get(..., True)`, so leaving the key out of an item counts as an independent session. This matches the API default but is worth noting.
20. Validation messages for empty `reason` or `note` are inconsistent between functions, and `escalation_reason` / `resolution_note` are overwritten with no history kept.
21. Test gaps: no tests for bool tier, normalized protected paths, reload plus chained amend, reload plus superseded push, ambiguous prefix, bare-string unverified, batch rollback of a resolve, stale or escalated resolve, or reopen with PendingUnverified. Each of these is a confirmed bug above.

Verdict: NEEDS_REVISION
