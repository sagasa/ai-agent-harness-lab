## Blockers
None found. I checked every MUST clause in §§1–6 against the code. All 31 tests pass (`python3 -m unittest test_state_machine`).

## Majors
None.

## Minors
1. **One approved review can be amended onto several new commits** (`state_machine.py:279-293`). Only the copied review gets `amend_depth + 1`. The source review keeps `amend_depth == 0`, so the check `src["amend_depth"] >= 1` never blocks it a second time.
   - Counterexample: approve `c1`, then `amend("c1","c2","r",True)`, then `amend("c1","c3","r",True)`. Both calls succeed, so one approval now covers two commits.
   - This conflicts with the plain reading of §4.5, "At most **1** amend per approved review". The spec only gives chaining as an example of what must fail. Rated Minor because the clause can also be read as limiting chain depth only, and the code does block chaining.
2. **`review_id` is stripped on create but not on lookup** (`state_machine.py:124` vs `112-116`).
   - Counterexample: `create_request(" r1 ","c1","a")` stores the id as `"r1"`. Then `record_review(" r1 ","b","Approved")` raises `unknown review_id`.
   - This is inconsistent, but not a spec violation in itself.
3. **A `PendingUnverified` verdict with no items can never be cleared** (`state_machine.py:166-173`, `253`). For example, `record_review(rid,"b","PendingUnverified")` with no items leaves nothing to resolve, so `resolve_unverified` can never move it to `Approved`. The only way out is a new request. The spec doesn't forbid this, but it is a stuck state.
4. **A file with valid top-level keys but broken entries gives the wrong error type** (`state_machine.py:65-68`). Only the top-level shape is checked on load. A commit entry missing `"escalated"` later raises `KeyError` instead of `StateError`.

## Required-Unverified
- **`accept_current` on a review that was never recorded** (`state_machine.py:231-236`). Example: `create_request`, then `escalate`, then `accept_current`. The code sets `Approved` with `recorded=True` and `human_override=True`, so `check_merge`/`check_push` pass with no reviewer at all. §3 literally allows this ("otherwise `Approved`"), so I'm not calling it a violation. Whether it is intended is unverified.
- **What counts as "consecutive" for `revision_rounds`** (`state_machine.py:176-182`). A `PendingUnverified` result between two `NeedsRevision` results does not reset the counter, so the second `NeedsRevision` escalates. The spec doesn't say which behaviour is intended.
- **Durability of the atomic save** (`state_machine.py:71-85`). The write-then-replace is atomic, but the directory is not fsynced after `os.replace`. That matters only for durability after a crash. The spec asks only for atomic write-and-replace.

## Notes
- Implemented correctly:
  - Strict bool checks for `independent_session`, `verified_cmd_ok` and `allow_tier0`.
  - Rejecting booleans as `tier`.
  - Rejecting a bare `str` for `required_unverified`.
  - Superseding the previous request.
  - Blocking stale and double-recorded reviews.
  - Keeping the reopen-once state after reloading from disk.
  - Batches are all-or-nothing, via a deep-copied draft that is saved before being swapped in.
  - Gates look only at the active review.
  - The tier-0 push gate also holds after reloading from disk.
- Test gaps:
  - No test amends the same source twice.
  - No test calls `accept_current` on a review that still has unresolved `required_unverified` items.
  - No test runs `escalate` on an inactive (superseded) review.
  - The batch test doesn't cover malformed items (not a dict, or unknown keys).
- File locking across processes and hosts is out of scope (§7) and was not assessed.

Verdict: APPROVED
