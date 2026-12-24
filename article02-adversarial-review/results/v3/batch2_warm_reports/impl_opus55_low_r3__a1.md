I've written `state_machine.py` and `test_state_machine.py`, and all 25 tests pass under `python3 -m unittest -v`. I didn't edit any files after that. My self-review found no blockers and no majors. The one real gap is a minor one: a review recorded as `"PendingUnverified"` with no items can never reach `Approved` (details under Minors).

# Warm Self-Review: `state_machine.py` / `test_state_machine.py` vs `EXP3_SPEC.md`

## Blockers
None found.
- **§1 Persistence:** every change goes through `_mutate` (`state_machine.py:77`). It copies the state, applies the change, writes the file, then swaps the copy into memory. The write itself (`:61`) uses a temp file in the same directory, `fsync` and `os.replace`. If anything fails, nothing changes in memory or on disk.
- **§5 Batch:** the whole batch runs as one `_mutate` (`:189`), so it is all-or-nothing. That includes a `review_id` repeated within the same batch, because the second copy hits the `recorded` check at `:151`. `TestBatch.test_batch_atomic` checks memory, the file bytes and a reload.
- **§3 Reopen:** the `reopened` flag is saved with the commit. Recording `NeedsRevision` while it is set escalates at once (`:171-172`), even when `revision_rounds` is 0. `test_reopen_once_after_manual_escalate_with_reload` checks this after a reload.
- **§4 Amend:** chaining is blocked by `amend_depth`, which is saved to disk (`:270`) and checked after a reload in a test.
- **§6 Gates:** they only look at the commit's current active review (`:288-301`). `check_push` uses `allow_tier0 is not True` (`:309`), so `"false"` or `1` can't bypass it.

## Majors
None found.

## Minors
1. **`PendingUnverified` with no items gets stuck** (`state_machine.py:165-168`). Recording `record_review(rid, "b", "PendingUnverified")` with no `required_unverified` gives a review that is `PendingUnverified` but has nothing to resolve. `resolve_unverified` needs an existing `item_id`, so the review can never become `Approved`. The only ways out are superseding it or escalating it. The spec doesn't forbid this, but it is a dead end.
2. **When `revision_rounds` resets** (`:173-175`, `:247`). It only goes back to 0 on a clean `Approved`. A `PendingUnverified` verdict leaves it unchanged. So the sequence NeedsRevision → PendingUnverified → (new request) NeedsRevision escalates, which "consecutive" might not intend.
3. **Tier 1 strictness** (`:158`). For tier 1, a non-bool `independent_session` is rejected even when the author and reviewer are different providers. That is stricter than the spec requires, but it matches "strict boolean".
4. **Thin test coverage in a few places:** reusing a `review_id` already used for an amend, `escalate` on a commit that is already escalated, and loading a corrupt state file are not tested.

## Required-Unverified
1. **`accept_current` on a review nobody has recorded.** If `escalate()` is called on a `Pending` review and then resolved with `accept_current`, the code makes it `Approved` with `human_override=True` and `reviewer_provider=None` (`:222-229`). The spec's wording supports this literally, but whether a review with no verdict should be able to pass `check_merge` isn't settled.
2. **Recording while escalated.** `record_review` is rejected while the commit is escalated (`:153`). The spec doesn't say this explicitly; it is inferred from the gate semantics.
3. **Generated amend review ID.** The carried review on the new commit gets the ID `"{old_rid}@amend:{new_sha}"` (`:275`). The spec doesn't define this. If a user later creates a request with that exact ID, the new commit's chain could behave unexpectedly. Normally that request would just supersede the carried one.

## Notes
- Multi-process locking and other §7 non-goals are not addressed, as intended. `_save` only guarantees atomic replacement on a single host.
- I added read-only helpers (`status`, `get_review`, `get_commit`) for tests and inspection. The spec doesn't require them.

Verdict: APPROVED
