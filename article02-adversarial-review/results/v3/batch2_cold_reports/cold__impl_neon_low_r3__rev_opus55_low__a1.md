## Blockers

None.

## Majors

1. **One approved review can be amended more than once (§4 rule 5).**
   - Evidence: `state_machine.py:375-377` computes `new_depth = source.amend_depth + 1`. That check only stops a chain (amending B after A→B). Nothing records that the source review has already been amended.
   - Counterexample (I ran it): `create_request('r1','A','x')` → `record_review('r1','y','Approved')` → `amend('A','B','r',True)` → `amend('A','C','r',True)`. The second call succeeds and returns `amend:r1:C`, so one approval has now been copied to two commits.
   - The spec says "At most **1** amend per approved review". The tests at `test_state_machine.py:198-223` only cover chaining, so this gap is not caught.

2. **`check_push` raises on a passing commit when `allow_tier0` is a non-bool (§6).**
   - Evidence: `state_machine.py:472-473` rejects any non-bool `allow_tier0` before it evaluates the commit.
   - Counterexample (I ran it): commit F is approved at tier=2. `check_push('F', allow_tier0=1)` raises `StateError`.
   - The spec says the function "MUST return `True` when the commit passes". It only requires that a non-bool must not *bypass* the tier-0 restriction. Rejecting the call outright goes beyond that, and push is refused for a commit that passes every gate. Treating any non-`True` value as `False` would satisfy both clauses.

## Minors

1. **IDs and items are checked for blanks but stored with their whitespace.** `review_id`, `commit_sha` and `required_unverified` entries are validated non-empty after stripping but saved unstripped (`state_machine.py:113-114`, `:50-54`). So `"abc"` and `" abc"` become two different commits, and `item_id` must match the stored string exactly. The spec does not require normalizing these, but it invites duplicates.
2. **`independent_session` is strictly checked at every tier.** A non-bool raises at tier 0 and tier 2 too (`state_machine.py:181-182`), but the spec only requires the strict check for tier 1. This is stricter than required and harmless.
3. **`required_unverified` is silently de-duplicated** (`state_machine.py:52-54`). The spec doesn't say whether duplicates should be kept or removed.
4. **No tests for several clauses:** two amends of the same source review, a `PendingUnverified` request being superseded during a reopened cycle, and `check_push` with a non-bool `allow_tier0` on a commit that passes.

## Required-Unverified

1. **`reopen_once` can be granted again and again.** When a reopened cycle re-escalates, `state_machine.py:224` resets `reopened_once` to `False`. After that, `resolve_escalation(..., 'reopen_once', ...)` is accepted again. I confirmed a second reopen on commit D: it ends with `reopened_once: True` and `revision_rounds: 2`. The section is titled "Single Reopen Rule", but the clause only describes "one reopened review cycle" per grant and never forbids a second grant. Whether a commit may be reopened only once in its lifetime is not stated.
2. **A `PendingUnverified` verdict with no items can get stuck.** `record_review(..., 'PendingUnverified')` with no `required_unverified` gives a status that `resolve_unverified` can never clear. `check_merge` rejects it permanently (I confirmed this on commit E). The only ways out are a new request or escalation. The spec doesn't say whether this is intended.
3. **The reopened restriction doesn't affect the gates.** If `escalate` is called on an already-`Approved` review and then `reopen_once` is chosen, `check_merge` passes right away while `reopened_once` is still `True`. The spec doesn't say whether the reopened restriction should block the gates.
4. **`accept_current` can approve a review nobody recorded.** If the active review is still `Pending` (escalated before any review was recorded), `state_machine.py:317-326` sets it to `Approved` with `tier=None` and `reviewer_provider=None`. That review then passes `check_push`. This literally matches the spec text, but it may not be intended.

## Notes

- The 12 existing tests all pass (`python3 -m unittest`).
- Batch atomicity holds: all items are applied to a deep-copied working state, and it is persisted only after every item succeeds (`state_machine.py:258-278`).
- Writes are atomic: temp file, then `fsync`, then `os.replace`.
- The reopened-cycle state (`reopened_once`) and `amend_depth` are saved in the JSON file, so they survive a reload.
- Multi-process file locking was not evaluated because it is listed as a Non-Goal in §7.

Verdict: NEEDS_REVISION
