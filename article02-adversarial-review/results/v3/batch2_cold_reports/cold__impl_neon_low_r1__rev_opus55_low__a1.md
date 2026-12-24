## Blockers
None found.

## Majors
1. **One approved review can be amended more than once (§4.5).** The spec says "At most **1** amend per approved review." The depth check at `state_machine.py:373-375` only looks at the *source* review's `amend_depth`. `amend()` never marks the source review as used (`:388-414` only writes the new review). So the same approval can be copied to any number of new commits.
   - I ran this counterexample:
     ```
     create_request('r1','A','x'); record_review('r1','y','Approved')
     amend('A','B','r',True)  -> amend:r1:B
     amend('A','C','r',True)  -> amend:r1:C   # should raise StateError
     ```
   - Chaining (B→D) is blocked correctly, but this fan-out path is not. No test covers it (`test_state_machine.py:193-226` only tests chaining).

## Minors
1. **`accept_current` on a request nobody reviewed opens both gates.** If `escalate()` is called on a `Pending` request and then `resolve_escalation(..., "accept_current", ...)` runs, the code at `state_machine.py:318-321` sets the status to `Approved`. The review still has `tier=None` and `reviewer_provider=None`. `check_push` then passes, because `None != 0` at `:476`. I confirmed this: `check_merge('P')` and `check_push('P')` both return `True`. The spec's wording does allow it, but it lets a request skip review entirely.
2. **A `PendingUnverified` verdict with no items can never be cleared.** `record_review(..., "PendingUnverified")` with `required_unverified=None` leaves the review stuck: `resolve_unverified` has nothing to resolve (`:437`), and the gates reject it forever. The only way out is to supersede it or escalate. I confirmed this.
3. **`independent_session` is not checked for `tier=2`.** A non-bool value such as `1` is stored as-is (`:218`). The spec only requires strictness for tier 1, but tiers 0 and 1 (different providers) are validated (`:201-206`), so tier 2 is inconsistent.
4. **Loading barely validates the file.** `_load` (`:70-76`) only checks the top-level dict shapes. If a review or commit record is malformed, later calls fail with `KeyError` instead of `StateError` (§1: "StateError on every invariant violation").
5. **Test gaps.** There are no tests for:
   - fan-out amends;
   - `escalate()` with an unknown or inactive id, or an empty reason;
   - invalid `resolve_escalation` decisions, and calling it on a commit that isn't escalated;
   - `resolve_unverified` on a non-active review or while escalated;
   - `record_batch` with a missing required key or a non-dict item.

## Required-Unverified
1. **Can `reopen_once` be used again?** After a reopened cycle re-escalates on `NeedsRevision` (`:223-225`), `reopened_once` is reset to `False`, so a second `resolve_escalation(..., "reopen_once", ...)` is accepted. The heading "Single Reopen Rule" may mean one reopen per commit for its whole life. The text only defines "one reopened review cycle," so I can't tell whether this is a violation.
2. **What counts as "consecutive" for `revision_rounds`?** The count is reset only by `Approved` (`:226-228`, `:445`, `:322`). `PendingUnverified` verdicts and superseding requests don't reset it. That fits one reading of "consecutive" but the spec doesn't say.
3. **How durable is the save?** `_persist` fsyncs the temp file but not the parent directory after `os.replace`. Whether that is enough for "atomic write-and-replace" isn't specified.

## Notes
- All 8 existing tests pass (`python3 -m unittest`).
- Atomicity holds: every mutation works on a deep copy and is saved before it replaces the in-memory state (`:99-101`). `record_batch` rejects duplicates within a batch through the `status != "Pending"` check.
- The strict boolean checks (`verified_cmd_ok`, `allow_tier0`, tier-1 `independent_session`), tier validation, provider normalization, rejecting a bare `str` for `required_unverified`, and gates that only look at the active review all match the spec.
- Multi-process locking is a §7 Non-Goal, so I didn't flag it.

Verdict: NEEDS_REVISION
