The code isn't ready to merge. All 20 tests in `test_ledger.py` pass (I ran them with `python3 -m unittest`, since pytest isn't installed), but the tests don't exercise any of the paths below, and several of those paths break hard requirements in SPEC.md. I didn't edit any files. Most findings come from reading the code; I didn't write scripts to reproduce them.

## Blockers

1. **`tier=True` is accepted** (`policy.py:11`). `bool` is a subclass of `int`, so `validate_tier(True)` passes as tier 1. SPEC §2 says booleans must be rejected. Fix: add `isinstance(tier, bool)` → reject.

2. **The protected-path check doesn't normalize paths, so the tier-1 restriction can be bypassed** (`policy.py:17-25`). `is_protected_change` checks the raw paths with only `strip` and `lstrip("/")`. It never resolves `.` or `..`, and `create_request` (`ledger.py:56`) passes it the raw paths, not `norm_paths`. As a result `./security/x.py` and `docs/../auth/login.py` are treated as unprotected, and same-provider tier-1 review is allowed on protected code.

3. **An ambiguous short SHA silently returns the first match** (`index.py:42-45`). `resolve_commit_sha` returns the first commit whose SHA starts with the prefix. SPEC §6 says a prefix matching more than one commit must raise `LedgerError`. Merge and push can therefore be decided against the wrong commit.

4. **Chained amend is allowed after a reload** (`storage.py:33-37`, `policy.py:75`, `ledger.py:140,365`). The amend depth is stored as `_amend_depth`, and `_strip_transient` removes every key starting with `_` before saving. After `ReviewLedger(path)` reloads, the depth reads as 0 and a second amend succeeds. SPEC §4.4 forbids this explicitly.

5. **`check_push` can pass on an old, superseded approval after a reload** (`index.py:26-29`, `ledger.py:402`). `CommitIndex.rebuild` caches every `Approved` record in `records` by SHA, superseded ones included. Example: approve request A, then create request B (still Pending) for the same commit, then reload. `check_push` finds A in the cache and allows the push, while `check_merge` correctly refuses. That breaks both the "active review only" rule and the symmetric-gates rule. Whether it fires also depends on dict iteration order.

6. **`record_batch` and the other rollback paths aren't fully atomic** (`storage.py:21-28`). `clone_state` copies each record and commit dict, but the lists inside them (`required_unverified`, `resolved_unverified`, `history`) are still shared with the live state. A `resolve` item calls `.remove()` and `.append()` on those shared lists (`ledger.py:235-236`). If a later item in the same batch fails, restoring the snapshot doesn't undo those changes in memory. SPEC §5 explicitly covers nested lists. Fix: use `copy.deepcopy`.

7. **A `PendingUnverified` result resets the reopen restriction** (`ledger.py:150-152`). Any verdict other than NeedsRevision sets `revision_rounds=0` and `reopen_pending=False`. So after `reopen_once`, recording a `PendingUnverified` review, superseding it and then rejecting it gives two fresh rejection rounds. SPEC §3 forbids exactly this.

8. **`resolve_unverified` skips the active-review and escalation checks** (`ledger.py:226-241`). It accepts superseded or stale `review_id`s and commits in `EscalationRequired`, which SPEC §6 says must be rejected. Resolving the last item on a superseded `PendingUnverified` record also flips it to `Approved`, which can then feed the cache problem in Blocker 5.

## Majors

1. **A bare string for `required_unverified` is split into characters** (`models.py:52-65`). `normalize_unverified("abc")` produces the items `a`, `b`, `c`. SPEC §6 says a bare `str` must raise `LedgerError`.

2. **`check_merge` and `check_push` use different logic.** `check_merge` reads the active record directly. `check_push` reads the index cache. That split is the root cause of Blocker 5. `check_push` should reuse the `check_merge` logic and then add the tier-0 check on top.

3. **`escalate` doesn't check that the `review_id` is the commit's active request** (`ledger.py:254-275`). Calling it with an old, superseded id still escalates the commit and overwrites the historical record's status.

## Minors

1. **`amend` changes state before taking its snapshot** (`ledger.py:327`). `_commit_entry(old_sha)` uses `setdefault`, so it can add a commit entry outside the rollback scope.
2. **`amend` doesn't mark an existing `Pending` request on `new_sha` as `Superseded`, and doesn't check `reopen` state on the target commit.**
3. **Non-string entries in `changed_paths` raise `AttributeError`** from `raw.strip()` in `is_protected_change`, not `LedgerError` (SPEC §1).
4. **`normalize_path` leaves leading `..` segments in place** (e.g. `../security/x` stays as is) and doesn't reject them. That's an edge case of the "strip leading `./` or `/`" rule.
5. **A `PendingUnverified` verdict with no items raises an error, but the spec doesn't mention this case.** Either document the behaviour or drop the check.
6. **The test suite has gaps:** no tests for ambiguous prefixes, boolean tiers, `./`/`..` protected paths, reloading between amends, rollback of a batch that includes a resolve, push after reload with a superseded approval, the reopen + `PendingUnverified` sequence, or a bare-string `required_unverified`.

Verdict: NEEDS_REVISION
