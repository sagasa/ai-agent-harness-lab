## Blockers

### B1 — Single-reopen restriction can be cleared without approval

**Spec:** §3, `EXP3_SPEC.md:32`  
**Evidence:** `state_machine.py:221–228, 291–292, 314–322`

Both `escalate()` and `accept_current` unconditionally clear `reopened_once`, including when unresolved items prevent approval.

Minimal counterexample:

```python
sm.create_request("r1", "c", "a")
sm.escalate("r1", "manual")
sm.resolve_escalation("c", "reopen_once", "retry")

sm.create_request("r2", "c", "a")
sm.record_review("r2", "b", "PendingUnverified", ["u"])
sm.escalate("r2", "manual")
sm.resolve_escalation("c", "accept_current", "accept")

sm.create_request("r3", "c", "a")
sm.record_review("r3", "b", "NeedsRevision")
sm.create_request("r4", "c", "a")  # Incorrectly succeeds
```

**Expected:** Immediate escalation on `r3`. The final call must raise `StateError`.

**Actual:** The restriction disappears while `r2` remains `PendingUnverified`. The next revision receives an unauthorized additional review cycle.

The same failure survives JSON serialization and deserialization.

**Test gap:** `test_state_machine.py:168–191` covers supersession during reopening but omits intervening manual escalation and unresolved human acceptance.

### B2 — One approved review can authorize arbitrarily many amendments

**Spec:** §4, `EXP3_SPEC.md:42–43`  
**Evidence:** `state_machine.py:373–375, 388–405`

The implementation checks the source amendment depth but increments only the destination's depth. The original approval remains reusable indefinitely.

```python
sm.create_request("r1", "c1", "a")
sm.record_review("r1", "b", "Approved")
sm.amend("c1", "c2", "first", True)
sm.amend("c1", "c3", "second", True)  # Incorrectly succeeds
sm.check_push("c3")                    # Returns True
```

**Expected:** The second amendment raises `StateError` under the one-amendment-per-approved-review rule.

**Actual:** Multiple distinct commits inherit the same approval and pass both gates. Reloading preserves the source's unused depth.

**Test gap:** `test_state_machine.py:207–220` checks chaining and destination conflicts, but never attempts two amendments from the same source to distinct unused destinations.

## Majors

### M1 — Nonconsecutive revision verdicts trigger escalation

**Spec:** §3, `EXP3_SPEC.md:26–27, 32`  
**Evidence:** `state_machine.py:221–228`

Outside a reopened cycle, `PendingUnverified` leaves the previous revision count untouched.

```python
sm.create_request("r1", "c", "a")
sm.record_review("r1", "b", "NeedsRevision")
sm.create_request("r2", "c", "a")
sm.record_review("r2", "b", "PendingUnverified", ["u"])
sm.create_request("r3", "c", "a")
sm.record_review("r3", "b", "NeedsRevision")
sm.create_request("r4", "c", "a")  # Unexpected StateError
```

**Expected:** The intervening verdict breaks the consecutive `NeedsRevision` sequence outside reopening.

**Actual:** `revision_rounds` reaches 2 and the commit enters `EscalationRequired`. The specification explicitly preserves the counter during reopening, but this implementation preserves it universally.

**Test gap:** `test_state_machine.py:142–191` covers consecutive revisions and reopened-cycle preservation separately. It misses this ordinary-cycle interruption.

## Minors

### m1 — Batch accepts tuples outside its declared input contract

**Spec:** §5, `EXP3_SPEC.md:46–47`  
**Evidence:** `state_machine.py:254–256`

```python
sm.record_batch(())  # Returns []
```

The specified outer container is a list. The implementation explicitly accepts tuples, allowing an invalid container through validation.

**Test gap:** `test_state_machine.py:228–261` exercises only list containers.

### m2 — Batch rollback coverage is incomplete

**Spec:** §5, `EXP3_SPEC.md:47`  
**Evidence:** `test_state_machine.py:232–245`

The rollback test covers duplicate IDs only. It checks merge rejection rather than complete state equality.

Missing regression cases include:

- A valid first item followed by a stale request.
- A valid first item followed by an invalid tier or malformed unresolved-item list.
- Complete before-and-after state comparison in memory and after reload.

The implementation's copy-before-commit design at `state_machine.py:257–275` appears sound for these validation failures. This is a coverage deficiency.

### m3 — Several mandatory rejection paths lack direct tests

**Evidence:** `test_state_machine.py:40–68, 103–166, 168–226`

| Required behavior | Spec lines | Missing direct coverage |
|---|---:|---|
| Reject inactive escalation | 27 | Superseded review ID |
| Reject resolution outside escalation | 30 | Existing non-escalated commit |
| Reject invalid unverified resolution | 51 | Unknown and superseded review IDs |
| Symmetric gate rejection | 54–55 | Unknown, `NeedsRevision`, and escalated commits through both gates |
| Reject ineligible amendment sources | 38–41 | Pending, unresolved, and escalated sources |

These omissions reduce regression protection. They do not independently establish implementation violations.

## Required-Unverified

### U1 — Repeated explicit `reopen_once` decisions

**Evidence:** `state_machine.py:223–225, 323–326`  
**Spec:** `EXP3_SPEC.md:32`

After a reopened review receives `NeedsRevision`, another explicit `reopen_once` decision is accepted.

The phrase “single reopen” suggests a possible lifetime restriction, but the specification does not explicitly require rejecting a second human reopening decision after escalation recurs. Clarification is necessary before classifying this as an independent violation. B1 remains independently demonstrable.

### U2 — Tier-2 `independent_session` validation

**Evidence:** `state_machine.py:191–207, 218, 80`  
**Spec:** `EXP3_SPEC.md:20–22`

Tier 2 accepts arbitrary `independent_session` values. A non-JSON-serializable value can consequently produce `TypeError` during persistence.

```python
sm.create_request("r", "c", "a")
sm.record_review("r", "b", "Approved", independent_session=object())
```

Strict boolean validation is expressly required for tier-1 same-provider review. Its applicability to tier 2 is unspecified, so this is an unresolved argument-boundary question.

### U3 — Validation of externally malformed persisted state

**Evidence:** `state_machine.py:64–76, 451–468`  
**Spec:** `EXP3_SPEC.md:6–7, 54–55`

Loading validates only the top-level dictionaries. An inconsistent persisted active-review reference can therefore associate a commit with another commit's approval.

The specification does not establish a recovery or validation contract for externally corrupted JSON. No ordinary public-API sequence producing that particular inconsistency was established.

## Notes

- Reviewed all seven specification sections and both Python files.
- Confirmed the principal counterexamples through read-only Python execution with persistence disabled, including a JSON round-trip for B1. Actual filesystem reload and the complete `unittest` suite were not executed to honor the no-file-edits instruction.
- Provider normalization, exact integer tier checks, strict tier-1 same-provider independence, unresolved approval conversion, amendment chaining prevention, and tier-0 push restrictions are consistent with the inspected clauses.
- Atomic replacement uses a temporary file, flush, `fsync`, and `os.replace` at `state_machine.py:78–101`.
- Section 7 non-goals are excluded from the findings.
- No files were edited.

Verdict: NEEDS_REVISION
