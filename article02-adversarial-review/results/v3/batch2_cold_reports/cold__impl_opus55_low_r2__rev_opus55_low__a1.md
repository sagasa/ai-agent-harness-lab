## Blockers

None found. All 27 tests pass (`python3 -m unittest test_state_machine`), and I confirmed the most important behaviours by running them directly.

## Majors

1. **One approved review can be amended more than once (fan-out)** — `state_machine.py:284-298`, against Spec §4.5 ("At most **1** amend per approved review").
   - The guard only reads the source review's `amend_depth`. The copy made for the new commit gets `amend_depth + 1`, but the source review itself is never marked as already amended. So chaining (amending B again) is blocked, but amending A again is not.
   - Counterexample (I ran this):
     ```
     create_request('r','A','x'); record_review('r','y','Approved')
     amend('A','B','x',True)   # ok
     amend('A','C','x',True)   # also succeeds → C is Approved
     ```
   - One approval ends up covering any number of commits. The spec's example only names chaining, but its headline rule is "at most 1 amend per approved review", and this breaks it.
   - The tests don't cover this case: `test_amend_ok_and_no_chain_after_reload` only checks chaining.

## Minors

1. **Loading a damaged state file can raise the wrong exception** — `state_machine.py:38-44`. Only the top-level keys are checked. A record with missing fields loads fine, then later raises `KeyError` instead of `StateError`.
   - I ran this: the file `{"reviews":{},"commits":{"A":{}}}` followed by `check_merge('A')` gives `KeyError`.
   - Invalid JSON raises `json.JSONDecodeError`. That is a `ValueError`, but not a `StateError`, so it misses §1 ("MUST be raised on every invariant violation").
2. **Lookup helpers raise `KeyError`** — `state_machine.py:92,95`. `get_review` and `get_commit` raise `KeyError` for unknown IDs, and they don't strip the ID the way the rest of the API does. These helpers aren't in the spec, so this is minor.
3. **Tier 1 with different providers rejects a non-bool `independent_session`** — `state_machine.py:176-177`. Passing `independent_session=1` with distinct providers raises an error. The spec only requires strict-bool checking when the providers are the same. This is stricter than the spec says, not more permissive.
4. **Gaps in test coverage** compared with §6:
   - No test that `check_merge`/`check_push` ignore an older, superseded approval, either in memory or after reload.
   - No test that `check_push` with `allow_tier0="false"` or `1` still refuses after reload.
   - No test for amend fan-out (Major 1).
   - From reading the code, all of these paths except fan-out behave correctly.

## Required-Unverified

1. **`accept_current` on an escalated request that was never reviewed** — `state_machine.py:240-246`. Calling `escalate()` on a `Pending` request and then `resolve_escalation(..., "accept_current", ...)` makes it `Approved` with `human_override=True`, and `check_merge` then returns `True`. I ran this.
   - Read literally, the spec allows it ("otherwise `Approved`"). Whether a human override should be able to approve a review that was never recorded is a policy call the spec doesn't settle.
2. **`revision_rounds` counts across superseded requests and resets on any approval** (`state_machine.py:127,184`). This matches "consecutive per `commit_sha`", but the spec doesn't define whether a new request resets the count.
3. **`escalate()` on a commit that is already escalated raises an error** (`state_machine.py:223-224`). The spec doesn't say what should happen here.

## Notes

- Persistence writes to a temp file, then fsyncs and replaces the original. If a save fails, the in-memory state is rolled back from a deep-copied snapshot. Batches are atomic both in memory and on disk, including duplicate IDs within one batch.
- The reopen-once state (`reopened`) is saved to disk, survives a reload, and is cleared only when the review reaches `Approved` with no unresolved items. That matches §3.
- `check_push` uses a strict `is not True` check on `allow_tier0`, so values like `"false"` or `1` don't bypass the tier-0 restriction. That matches §6.
- The amend review ID is predictable (`rid::amend::sha`), so it could collide with a review ID a user chooses, though the collision is detected and raises an error. Locking across multiple processes is a non-goal in §7 and isn't flagged.

Verdict: NEEDS_REVISION
