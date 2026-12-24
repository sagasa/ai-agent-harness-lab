## Blockers

### B1. JSON round-trip can transfer approval to a different commit

**Spec:** §§1, 6 — persistence and active-review-only gates.  
**Evidence:** `state_machine.py:17–19, 30–31, 37, 45–48, 59–73, 156–168`.

The implementation accepts distinct Python strings that serialize to identical JSON object keys. Reloading silently collapses their commit records.

Minimal counterexample, starting with an empty machine:

```python
x = "\U0001f600"
y = "\ud83d\ude00"
assert x != y

m.create_request("a", x, "A")
m.create_request("b", y, "A")
m.record_review("b", "B", "Approved")

m.check_merge(x)  # StateError, correctly Pending
```

After `m = ReviewStateMachine(path)`:

```python
m.check_merge(x)  # True — incorrect
m.check_push(x)   # True — incorrect
```

I reproduced both incorrect gate results using the implementation's JSON serialization and deserialization behavior in memory.

The specification accepts non-empty strings as commit identifiers. It imposes no hexadecimal or Unicode scalar-value restriction that would exclude this counterexample.

**Impact:** A pending commit acquires another commit's approval after reload. The original commit record is lost.

### B2. JSON round-trip can bypass provider independence

**Spec:** §§1, 2 — normalized provider inequality at tier 2.  
**Evidence:** `state_machine.py:17–19, 30–31, 37, 61, 95–103`.

The same serialization defect changes provider identity across reloads.

```python
provider = "\ud83d\ude00"
m.create_request("a", "x", provider)

m = ReviewStateMachine(path)
m.record_review("a", provider, "Approved", tier=2)
```

The persisted author becomes `"\U0001f600"` after JSON decoding. The reviewer remains the original surrogate-pair string. The equality check at line 102 therefore fails to recognize the identical supplied provider.

**Impact:** The same provider can approve its own request at tier 2.

## Majors

### M1. Duplicate review IDs can be accepted after reload

**Spec:** §§1, 2 — duplicate `review_id` must raise `StateError`.  
**Evidence:** `state_machine.py:30–31, 37, 52–56, 60–64, 70–73`.

```python
rid = "\ud83d\ude00"
m.create_request(rid, "x", "A")

m = ReviewStateMachine(path)
m.create_request(rid, "y", "B")  # Incorrectly accepted
```

Reload changes the original dictionary key to its single-code-point equivalent. The duplicate check examines the original surrogate-pair representation and misses the existing request.

A subsequent reload can collapse the two review records, leaving commits referring to the wrong review.

This shares the persistence defect underlying B1 and B2.

## Minors

### m1. Batch rollback tests do not compare complete in-memory state

**Spec:** §5.  
**Evidence:** `test_state_machine.py:70–83`, particularly lines 74–79.

The test compares disk bytes exactly but checks in-memory rollback through the gates for commit `"x"` only.

A partial mutation to revision counters, evidence, another commit, or review metadata could escape these assertions.

The implementation's copy-before-mutation approach at `state_machine.py:83–89` appears correct. This is a regression-coverage gap.

### m2. Reopen tests do not establish preservation of revision counters

**Spec:** §3.  
**Evidence:** `test_state_machine.py:85–110`; `state_machine.py:114–117`.

The tests establish immediate re-escalation, but that behavior follows independently from `commit["reopened"]`.

An implementation that incorrectly resets `rounds` during the reopened cycle could still pass every existing reopen assertion.

### m3. Several required rejection paths lack direct regression coverage

| Required behavior | Implementation | Test gap |
|---|---|---|
| Reject unknown escalation IDs | `state_machine.py:51–56, 119–124` | `test_state_machine.py:48–59` checks stale IDs only |
| Reject escalation resolution outside escalation | `state_machine.py:126–131` | `test_state_machine.py:112–127` checks invalid decisions and notes during escalation |
| Reject recording during escalation | `state_machine.py:56, 93` | `test_state_machine.py:85–110` checks request creation during escalation |
| Reject amend of an escalated approval | `state_machine.py:156–159, 170–175` | `test_state_machine.py:129–141` does not escalate the source |
| Preserve identifier and provider identity through JSON | `state_machine.py:17–19, 30–37` | No corresponding tests |

## Required-Unverified

- **Physical filesystem persistence and replacement.** `state_machine.py:33–42` uses a temporary file in the destination directory followed by `os.replace`, which is structurally consistent with §1. I did not execute filesystem-writing tests because of the read-only review instruction.
- **Repeated `reopen_once` decisions.** `state_machine.py:129–136` permits another `reopen_once` after a reopened review causes re-escalation. Section 3 establishes immediate re-escalation and retention of the reopened restriction, but does not explicitly specify whether a human may authorize another reopening at that point. I have not classified this as a confirmed violation.
- **Whitespace-equivalent unresolved identifiers.** `state_machine.py:106, 148–151` strips and deduplicates item identifiers. The specification does not establish whether whitespace-equivalent or duplicate identifiers represent separate obligations.

## Notes

- All eight existing tests passed with filesystem persistence redirected to an in-memory JSON substitute. This verifies their transition assertions under that substitute, while leaving actual filesystem behavior unverified.
- The remaining inspected clauses appear consistent with the specification, including strict tier validation, ordinary provider normalization, supersession, effective `PendingUnverified` status, human-override amend restrictions, amend-depth enforcement, batch staging, evidence resolution, and strict tier-0 push authorization.
- B1, B2, and M1 have a common root cause. Persistence must preserve the identity of accepted strings across JSON round-trips.
- No Section 7 non-goals were counted as findings.
- No files were edited.

Verdict: NEEDS_REVISION
