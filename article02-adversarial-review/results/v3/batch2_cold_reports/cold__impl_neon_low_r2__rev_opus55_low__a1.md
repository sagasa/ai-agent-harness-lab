## Blockers

None found. The full suite passes (13 tests, OK). Every clause in §§1–6 has a matching code path.

## Majors

1. **One approved review can be amended onto any number of new commits (§4.5).**
   - Spec: "At most **1** amend per approved review (`amend_depth <= 1`)".
   - Code: `state_machine.py:359` only checks the source review's `amend_depth`. That field is set on the *new* review (`:386`) and never on the source, and nothing records that the source has already been amended.
   - Reproduced counterexample:
     ```
     create_request('r1','A','x'); record_review('r1','y','Approved')
     amend('A','B','ok',True)  -> amend:r1:B
     amend('A','C','ok',True)  -> amend:r1:C   # second amend of the same review is accepted
     ```
   - Result: one non-override approval can approve any number of commits, and none of the copies is blocked from merge or push.
   - Tests: `test_amend_rules_and_no_chaining_across_reload` (`test_state_machine.py:196-220`) only covers chaining (B→C). It never amends the same source twice.

## Minors

1. **`PendingUnverified` with no unverified items can never be resolved.** `record_review('r','y','PendingUnverified')` with no `required_unverified` sets status `PendingUnverified` with an empty item list (reproduced: `PendingUnverified []`). `resolve_unverified` needs an existing `item_id` (`:421`), so the review can never become `Approved`. The only way out is a new request. The spec doesn't forbid this, but it leaves an active review stuck.
2. **`review_id` and `commit_sha` are checked but never stripped.** `_validate_non_empty_str` (`:21-24`) returns the value unchanged, so `"abc"` and `" abc "` are stored as two different commits. That lets a caller bypass the supersede, escalation and `check_*` gates by adding whitespace. The spec only says "non-empty after stripping", so this is not a strict violation.
3. **`item_id` gets a weaker check than the other strings.** `resolve_unverified` (`:405`) uses `not item_id`, not `.strip()`. A whitespace-only `item_id` fails with a different message than the other fields, though it still raises `StateError`.
4. **Test gaps:**
   - Nothing checks that `check_merge`/`check_push` reject `NeedsRevision` and `PendingUnverified` after a reload.
   - No test calls `escalate` on a superseded (inactive) review.
   - No test passes an unknown or non-escalated `commit_sha` to `resolve_escalation`.
   - Nothing checks that `record_batch` failures caused by a non-dict item or a missing key leave disk state unchanged.

## Required-Unverified

1. **Can `reopen_once` be used more than once?** The code lets a commit escalate → `reopen_once` → escalate → `reopen_once` indefinitely. The test at `test_state_machine.py:184` explicitly expects the second reopen to work. The section title "Single Reopen Rule" suggests one reopen per commit, but the body ("for **one** reopened review cycle") can be read either way. This needs the spec author to decide; it may need to be promoted to a Major.
2. **What "consecutive" means for `revision_rounds`.** Rounds are only reset on `Approved` (`:220-222`, `:318-319`, `:429-430`). Reproduced: NeedsRevision → `PendingUnverified` (on a new request) → NeedsRevision escalates with `revision_rounds=2`, even though the two NeedsRevision rounds weren't back to back. Whether a `PendingUnverified` in between should break the streak isn't specified.
3. **`accept_current` on a review that was never reviewed.** If a `Pending` review is escalated manually and then resolved with `accept_current`, it becomes `Approved` with `tier=None` and `reviewer_provider=None`. `check_push` then passes because `tier != 0`. The spec allows a human override, but the push gate for this case is unspecified. `amend` correctly rejects it (`human_override`).
4. **`record_review` is rejected while the commit is in `EscalationRequired` (`:187`).** This seems reasonable, but the spec doesn't require it.

## Notes

- Out of scope under §7, so not flagged:
  - `_load` only checks the top-level structure.
  - No multi-process locking.
- Atomic persistence works: temp file + `fsync` + `os.replace`, and `self._state` is only swapped after a successful write (`:107-109`). In-memory state is safe on failure because every mutation works on a deep copy.
- `record_batch` is atomic. It works on one deep copy and writes it once, and a repeated `review_id` within a batch is rejected through the `status != "Pending"` check.
- Strict-boolean handling is correct:
  - `independent_session` and `verified_cmd_ok`: non-bools raise.
  - `allow_tier0`: non-bools raise, so they never bypass the tier-0 check.

Verdict: NEEDS_REVISION
