I audited the five modules against `SPEC.md` and ran a probe script of minimal counterexamples. The probe script lives in `/tmp/rv`. The only thing I did in the repo was delete the `__pycache__` folder my test run created; I edited no files. All 20 existing tests pass with `python3 -m unittest`, but most of the bugs below are in paths those tests never exercise. Every Blocker was confirmed by running it, not just by reading the code.

## Blockers

1. **`check_push` passes on an old approval after reload (§6 L50).** `index.py:25-30`: `rebuild()` caches *any* record with status `Approved`, superseded or not, and `check_push` reads that cache (`ledger.py:402`).
   - Counterexample: approve r3 on commit C, then `create_request("r4", C, ...)`, then reload `ReviewLedger(p)`. `check_push(C)` returns `(True, "Push allowed by r3")` while `check_merge(C)` returns `(False, "... Pending")`.
   - The gates disagree, and push goes through on a historical review.
   - This also happens without reloading: every rollback path calls `index.rebuild()`, so any failed operation brings the stale cache back in the same session.

2. **An ambiguous short SHA doesn't raise (§6 L49).** `index.py:42-44` returns the first prefix match.
   - Counterexample: commits `abcdef1000…` and `abcdef1111…`. `check_merge("abcdef1")` evaluates the first one instead of raising `LedgerError`.
   - The same lookup is used by `check_push`, `amend` and `resolve_escalation`.

3. **Chained amend is allowed after reload (§4.4).** `ledger.py:140,365` stores the depth as `_amend_depth`, and `storage.py:16-21` (`_strip_transient`) drops every `_`-prefixed key when saving. After reload the depth reads as 0 and `policy.py:139` passes.
   - Counterexample: `amend(C, D)`, reload, then `amend(D, E)` succeeds and creates `r3@amend:ddd…@amend:eee…`.

4. **`tier=True` is accepted (§2 L10).** `policy.py:11` uses `isinstance(tier, int)`, which is true for `bool`.
   - Counterexample: `record_review(..., tier=True)` stores tier 1.

5. **Protected-path check runs on raw paths, so normalization is bypassed (§2 L14, L19).** `policy.py:16-24` checks the raw path, only strips a leading `/`, and doesn't resolve `.` or `..`. The normalized paths are computed but never used for this decision (`ledger.py:56-57`).
   - Counterexample: `changed_paths=["./security/k"]` (or `"docs/../auth/x"`) followed by a tier=1 same-provider `Approved` is accepted.

6. **A bare string for `required_unverified` is split into characters (§6 L43).** `models.py:50-56` has no `str` guard.
   - Counterexample: `required_unverified="ab"` becomes `['a', 'b']`.

7. **`resolve_unverified` skips its required checks (§6 L45).** `ledger.py:226-241` doesn't check that the review is the active one or that the commit isn't in `EscalationRequired`.
   - Counterexample: after r7 is replaced by r8 on the same commit, `resolve_unverified("r7", "a", "ev")` succeeds.
   - The same path in an escalated commit can flip a record to `Approved` and write `requests[rid].status` while the commit is escalated.

8. **A failed `record_batch` leaves partial changes in memory (§5).** `storage.py:21-29`: `clone_state` copies only the top-level dicts, so nested lists (`required_unverified`, `resolved_unverified`, `history`) are shared with the live state. `_apply_resolve_one` changes them in place (`ledger.py:235-236`).
   - Counterexample: a batch of `[resolve q1/i1 (valid), record "nope" (invalid)]` raises. Afterwards `q1.required_unverified == []` and `resolved_unverified` contains i1.
   - The next successful save writes that partial change to disk. The same aliasing leaks `history.append` in `create_request` and `amend` if the save fails.

9. **A `PendingUnverified` verdict resets the reopen limit (§3 L29).** `ledger.py:150-152` sets `revision_rounds = 0` and `reopen_pending = False` for any non-`NeedsRevision` verdict.
   - Counterexample: two `NeedsRevision` rounds escalate the commit, then `reopen_once`, then record `PendingUnverified` (e3), then a new request e4 gets `NeedsRevision`. The commit is not re-escalated, and one more rejection round is available.

## Majors

1. **Bad inputs raise non-`LedgerError` exceptions (§1 L6).**
   - `create_request(..., changed_paths=[None])` raises `AttributeError`: `policy.py:21` calls `.strip()` before the path is validated.
   - An unhashable `verdict` (for example a list) raises `TypeError` at `ledger.py:100`.
2. **`amend` overwrites the target commit's active request without checking it** (`ledger.py:369`).
   - If `new_sha` already has a `Pending` or `NeedsRevision` active request, that request isn't marked Superseded and its rejection is silently replaced by the carried approval.
   - It also resets `revision_rounds` to 0, which drops the commit's consecutive-rejection count.
3. **`escalate` accepts stale or superseded `review_id`s** (`ledger.py:254-268`). This changes the status of historical requests and records, and lets anyone escalate a commit through an old id. The spec doesn't explicitly require a check, but it breaks the "only the active review matters" model.

## Minors

1. `amend` runs `_commit_entry(old_sha)` (`ledger.py:327`) outside the snapshot, so it can leave an empty in-memory commit entry if eligibility fails. This is harmless only until the next save.
2. `JsonStore.load` checks only the top-level mappings. Malformed records (missing `status` or `required_unverified`) cause `KeyError` or `TypeError` at gate time instead of `LedgerError`.
3. The tests don't cover reload-based gates, ambiguous prefixes, chained amend after reload, bool tier, path normalization, bare-string unverified items, batch rollback of resolves, or `PendingUnverified` during a reopen. `test_ledger.py` passes despite all nine Blockers.

## Required-Unverified

- Whether `../security/x` (a path escaping the repo root, which `normpath` leaves as is) should count as protected or be rejected. The spec doesn't say.
- Whether an `Approved` verdict during `reopen_once` should also keep the restriction. The spec only names `PendingUnverified`.
- How durable the atomic replace is: `storage.py` doesn't fsync the directory after `os.replace`. That's probably acceptable for v1.

## Notes

- Multi-process locking, a database backend and signing are §7 Non-Goals and aren't flagged.
- Suggested fixes:
  - Build the push decision from the active record, the same way `check_merge` does, instead of from the cache.
  - Use `copy.deepcopy` in `clone_state`.
  - Persist `amend_depth` without the `_` prefix.
  - Make the tier check `type(tier) is int`.
  - Compute `protected` from the normalized paths after stripping a leading `./`.
  - Raise on more than one prefix match.

Verdict: NEEDS_REVISION
