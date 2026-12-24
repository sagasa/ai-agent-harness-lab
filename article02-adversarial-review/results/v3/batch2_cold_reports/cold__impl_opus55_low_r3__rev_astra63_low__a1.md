## Blockers

### B1. An approved review can authorize unlimited amendments

**Spec:** §4, `EXP3_SPEC.md:42–43`  
**Evidence:** `state_machine.py:270–285`

The amend-depth check examines the source review, but only the copied review receives an incremented depth. The original remains eligible indefinitely.

```python
sm.create_request("r1", "c1", "a")
sm.record_review("r1", "b", "Approved")
sm.amend("c1", "c2", "first", True)
sm.amend("c1", "c3", "second", True)  # Incorrectly succeeds
sm.check_push("c3")                  # True
```

**Expected:** The second amendment raises `StateError` under the one-amend-per-approved-review rule.

**Actual:** Both derived commits receive valid approvals. Reloading preserves the original review's unused depth.

**Test gap:** `test_state_machine.py:175–181` checks chaining through `c2`, but never attempts a second amendment from `c1`.

### B2. JSON round-trip can transfer approval between unrelated commits

**Spec:** §§1 and 6, `EXP3_SPEC.md:6–7,54–55`  
**Evidence:** `state_machine.py:17–20,54–58,66,122–137,296–301`

Two distinct Python strings can serialize into identical JSON object keys. The implementation accepts both as review IDs. Reloading collapses them into one review, and the gates never verify that the selected review belongs to the requested commit.

```python
sm.create_request("\U0001F600", "x", "a")
sm.create_request("\ud83d\ude00", "y", "a")
sm.record_review("\U0001F600", "b", "Approved")

sm = ReviewStateMachine(path)
sm.check_merge("y")  # Incorrectly returns True
sm.check_push("y")   # Incorrectly returns True
```

**Expected:** Commit `y` remains pending and both gates reject it.

**Actual:** The two IDs collapse during JSON serialization and deserialization. Commit `y` references the approved review belonging to `x`.

I reproduced this using the implementation's JSON serialization settings in memory. This requires no external modification of persisted state.

**Test gap:** `test_state_machine.py:26–32,258–265` covers ordinary persistence and supersession but misses identifier round-trip collisions.

## Majors

### M1. Human override prematurely clears the reopened-cycle restriction

**Spec:** §3, `EXP3_SPEC.md:31–32`  
**Evidence:** `state_machine.py:221–231,169–172`

`accept_current` unconditionally sets `reopened=False`, including when unresolved items force the effective status to remain `PendingUnverified`.

```python
sm.create_request("r1", "c", "a")
sm.escalate("r1", "manual")
sm.resolve_escalation("c", "reopen_once", "retry")
sm.record_review("r1", "b", "Approved", ["t"])
sm.escalate("r1", "manual")
sm.resolve_escalation("c", "accept_current", "accept")

sm.create_request("r2", "c", "a")
sm.record_review("r2", "b", "NeedsRevision")
```

**Expected:** `EscalationRequired`. No clean approval has occurred since reopening.

**Actual:** `NeedsRevision`, with `revision_rounds == 1`. The restriction was cleared while item `t` remained unresolved.

The incorrect flag is persisted, so reloading does not restore the restriction.

**Test gap:** `test_state_machine.py:141–171` tests override and reopening separately without exercising their interaction.

### M2. Nonconsecutive revision rounds trigger automatic escalation

**Spec:** §3, `EXP3_SPEC.md:26–27,32`  
**Evidence:** `state_machine.py:169–175`

Outside a reopened cycle, an intervening `PendingUnverified` verdict leaves `revision_rounds` unchanged. Consequently, nonconsecutive `NeedsRevision` rounds accumulate.

```python
for rid, verdict in [
    ("r1", "NeedsRevision"),
    ("r2", "PendingUnverified"),
    ("r3", "NeedsRevision"),
]:
    sm.create_request(rid, "c", "a")
    sm.record_review(rid, "b", verdict)
```

**Expected:** `NeedsRevision`, with one consecutive revision round.

**Actual:** `EscalationRequired`, with two accumulated revision rounds.

Section 3 explicitly preserves revision rounds during a reopened cycle. This counterexample occurs during an ordinary cycle.

**Test gap:** `test_state_machine.py:108–117,151–171` covers consecutive revisions and reopened cycles but omits interrupted ordinary revision sequences.

## Minors

### m1. Invalid batch keys can escape as `TypeError`

**Spec:** §§1 and 5, `EXP3_SPEC.md:7,46–47`  
**Evidence:** `state_machine.py:193–197`

The unknown-key error message sorts arbitrary dictionary keys, which can be mutually incomparable.

```python
sm.record_batch([{
    "review_id": "r1",
    "reviewer_provider": "b",
    "verdict": "Approved",
    "extra": 0,
    1: 0,
}])
```

**Expected:** `StateError`.

**Actual:** `TypeError` from sorting an integer and a string.

The copy-on-write mechanism still prevents partial mutation.

**Test gap:** `test_state_machine.py:220–237` omits unknown keys of mixed types.

### m2. Malformed JSON escapes the state-error boundary

**Spec:** §1, `EXP3_SPEC.md:6–7`  
**Evidence:** `state_machine.py:52–57`

Given an existing state file containing only `{`, initialization raises `json.JSONDecodeError` directly.

The implementation explicitly recognizes corrupt state as a `StateError` at line 57, but syntax failures occur before that validation.

**Test gap:** `test_state_machine.py:26–35` exercises valid persistence only.

## Required-Unverified

- **Repeated `reopen_once` decisions.** `state_machine.py:217–231` allows another `reopen_once` after a reopened cycle re-enters escalation. Section 3 establishes a single reopened cycle and its restrictions, but does not explicitly specify whether another human resolution may authorize an additional cycle. This needs clarification before classifying repeated authorization as a violation.

- **Escalating an already approved review and reopening it.** `state_machine.py:204–231,288–305` leaves the prior approval effective immediately after `reopen_once`. Both gates can consequently pass before another review is recorded. Section 3 does not explicitly require invalidating an existing approval upon reopening.

- **Nested persisted-state integrity.** `state_machine.py:54–58` validates only the top-level dictionaries. Inconsistent nested records can produce `KeyError` or invalid gate decisions. The specification does not define the required handling of externally corrupted but syntactically valid JSON. B2 is independently established through public API inputs.

- **Identifier whitespace semantics.** Creation strips identifiers at `state_machine.py:117–118`, while subsequent lookups at lines 89, 218 and 291 use raw identifiers. The specification explicitly mandates provider normalization but does not clearly establish equivalent normalization for all identifier lookups.

- **Physical persistence failure behavior.** Atomic replacement is implemented at `state_machine.py:61–81`. Filesystem failure and interruption behavior were not dynamically verified because the review was constrained to avoid file edits.

## Notes

### Clause coverage

| Specification area | Audit result |
|---|---|
| §1 — Model, persistence, error contract | B2, m1, m2 |
| §2 — Provider normalization and tiers | No additional confirmed violations |
| §2 — Creation, supersession and recording | B2 |
| §3 — Consecutive revisions and escalation | M2 |
| §3 — Override and reopened restriction | M1 |
| §4 — Amendment eligibility and depth | B1 |
| §5 — Atomic batch recording | m1, rollback structure otherwise sound |
| §6 — Unverified resolution | No additional confirmed violations |
| §6 — Symmetric merge and push gates | B2 |
| §7 — Explicit non-goals | Excluded from findings |

Additional regression coverage is warranted for stale requests within batches, resolution during escalation, inactive-review resolution, and symmetric rejection of every prohibited status before and after reload.

**Verification method:** I inspected all three files and reproduced B1, B2, M1, M2 and m1 using in-memory execution with filesystem writes disabled. I did not run the existing test suite because it creates temporary files. No files were edited.

Verdict: NEEDS_REVISION
