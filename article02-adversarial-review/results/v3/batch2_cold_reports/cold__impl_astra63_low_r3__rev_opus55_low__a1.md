## Blockers
None found.

## Majors
None found. I checked every clause in §1–§6 against the code. All 8 tests pass (`python3 -m unittest`: `Ran 8 tests ... OK`).

## Minors
1. **`reopen_once` writes a verdict nobody gave.** At `state_machine.py:135-136`, if the active review is `Approved` (for example, after a manual `escalate()` on an approved review), `reopen_once` changes its status to `"NeedsRevision"`. §3 says `reopen_once` only clears `EscalationRequired` for one cycle. It does not say the stored review status should change.
   - Counterexample (reproduced): `create_request('c','z','A')`, `record_review('c','b','Approved')`, `escalate('c','why')`, `resolve_escalation('z','reopen_once','n')` → `request:c` status is `NeedsRevision`.
   - Impact is limited: a new request is still allowed, and failing closed is safe. But the stored history is wrong.
2. **A bad state file raises the wrong error.** At `state_machine.py:30-31`, a corrupt or malformed JSON file raises `JSONDecodeError`/`KeyError`, not `StateError`. §1 only requires loading, so this is defensive, not a violation.
3. **Writes are not flushed to disk.** `_save` (`state_machine.py:33-42`) does write-and-replace correctly but never calls `fsync`. A crash right after the replace could leave an empty or partial file on some filesystems. This is about durability; atomicity itself is met.
4. **Test coverage gaps** (behaviour checked by hand, but no test pins it):
   - Recording an explicit `"PendingUnverified"` verdict with no items.
   - `reopen_once` when the active review is `Approved`.
   - Tier-1 with different providers and a non-bool `independent_session`. Line 101 rejects it, which is stricter than the spec but not tested.
   - An amend where the target commit already exists without an active review. This can't happen today, because every commit entry has an `active` key.

## Required-Unverified
1. **`PendingUnverified` with no items can never be cleared.** `record_review(id, r, "PendingUnverified")` with no `required_unverified` leaves the review stuck: `resolve_unverified` needs an existing item, and the gates reject it. I reproduced this: status `PendingUnverified`, `items: []`, and `check_merge` raises. The spec doesn't say what should happen here. Failing closed looks intended, but it is unconfirmed.
2. **`accept_current` on a review nobody has reviewed.** After `escalate()` on a still-`Pending` review, `accept_current` (`state_machine.py:137-142`) sets it to `Approved` with `human_override=True` and no reviewer. This follows §3's literal text. Whether a human can approve without any reviewer verdict is a policy question.
3. **Amended reviews can't be used with `escalate`/`resolve_unverified`.** An amended review is stored under the key `amend:request:<id>` (`state_machine.py:179`). That key can't be reached through the `review_id` API, so `escalate`/`resolve_unverified` can't target an amended commit. A new `create_request` still works. The spec is silent on this.

## Notes
- **Clauses confirmed correct:**
  - Strict booleans: `independent_session`, `verified_cmd_ok`, `allow_tier0` (`state_machine.py:101,103,167,173`).
  - Bool-excluding tier check (line 98).
  - Bare `str` rejected for `required_unverified` (line 105).
  - Batch atomicity: everything runs on a `deepcopy` and is saved once, after all items pass (lines 81-89).
  - Re-escalation on `NeedsRevision` during a reopened cycle survives a reload, because `reopened` is persisted (line 115).
  - The amend-chain limit survives a reload, because `amend_depth` is copied as 1 (lines 178-180).
  - Gates look only at the active review (lines 156-160).
- §7 non-goals (multi-process locking, databases, signatures, access control) were not evaluated.

Verdict: APPROVED
