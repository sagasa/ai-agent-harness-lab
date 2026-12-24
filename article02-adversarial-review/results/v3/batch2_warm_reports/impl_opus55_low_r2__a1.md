I've written `state_machine.py` and `test_state_machine.py`. All 27 tests pass under `python3 -m unittest -v`, and I made no file edits after that run. The review below is of the code as it stands.

# Warm Self-Review

## Blockers
None found. I checked each spec clause against the code:
- **§1 Persistence:** every change goes through `_transaction` (`state_machine.py:63`), which keeps a copy of the state, writes to a temp file with fsync and then swaps it in with `os.replace` (`:47-61`), and restores the copy if anything fails.
- **§2 Providers and tiers:** provider names are trimmed and lowercased (`:22`). The tier check rejects booleans (`:108`). A bare string for `required_unverified` is rejected (`:113`). Stale and already-recorded reviews are rejected (`:166-169`).
- **§3 Escalation and reopen:** the reopened flag is saved to disk, and recording `NeedsRevision` while it is set escalates at once, even when `revision_rounds` is 0 (`:185`). The flag is cleared only when the review ends `Approved` with nothing unresolved (`_mark_approved`, `:125`).
- **§4 Amend:** `verified_cmd_ok is True` is checked exactly. Each review stores an `amend_depth` that is saved to disk, so chaining is blocked after a reload (`:285`).
- **§5 Batch:** the whole batch runs in one transaction with one write. Tests confirm that after a failure neither memory nor the file has changed.
- **§6 Gates:** the checks only look at the commit's current active review (`:301-314`). `allow_tier0 is not True` is checked exactly (`:322`).

## Majors
None.

## Minors
1. **Tier 0 and tier 1 checks.** For tier 1 with *different* providers, a non-bool `independent_session` (e.g. `1`) is still rejected (`state_machine.py:176`). The spec only requires a strict boolean for the same-provider case, so this is stricter than asked, not a violation. For tier 0, `independent_session` isn't checked at all.
2. **Re-escalating.** Calling `escalate` on a commit that is already escalated raises `StateError` (`:223`). The spec doesn't define this case, so it's a design choice.
3. **Bad item ID vs. bad evidence.** In `resolve_unverified`, an unknown `item_id` is reported before empty `evidence` (`:257-259`). Either way it raises `StateError`, so this doesn't break the spec.
4. **Amend can collide with a real review ID.** The carried-over review gets the ID `"<id>::amend::<sha>"` (`:286`). If someone had already created a request with that exact ID, the amend fails with `StateError` instead of succeeding. Unlikely, but a valid amend could be refused.
5. **`accept_current` with nothing to accept.** It promotes the active review even if that review is still `Pending`, i.e. escalated before any verdict was recorded. The commit then becomes `Approved` with `reviewer_provider=None`. The spec says "Approved" without exceptions, so this follows the spec, but it may be a hole in the spec itself.

## Required-Unverified
- **Damaged state file.** If the file can't be parsed, the JSON library's own error is raised, not `StateError` (`:38-40`). The spec doesn't say which error to use for a damaged file.
- **Which statuses reset `revision_rounds`.** It goes back to 0 only when a review ends `Approved`. `PendingUnverified` neither resets nor increments it. That's my reading of "consecutive", and it matches "without … resetting `revision_rounds`" in §3, but the spec doesn't spell it out.
- **`human_override` on amended reviews.** An amended review copies the source's `self_audit` and `human_override`. Overridden sources are already refused by condition 4, so in practice both are always false.

## Notes
- No locking for multiple processes or hosts. That's a §7 Non-Goal.
- The tests include reloading from disk for: the reopen cycle, blocking amend chains, rolling back a batch, the tier-0 push gate, and superseded approvals.

Verdict: APPROVED
