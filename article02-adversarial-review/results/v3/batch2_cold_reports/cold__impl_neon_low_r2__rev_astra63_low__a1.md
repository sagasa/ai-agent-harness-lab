## Blockers

### B1. One approved review can authorize unlimited amendments

**Spec:** §4.5 — At most one amend per approved review.

**Evidence:** `state_machine.py:359–360, 373–400`

The implementation checks the source's `amend_depth` but increments only the destination's depth. The original approval remains reusable indefinitely.

```python
sm.create_request("r1", "A", "alice")
sm.record_review("r1", "bob", "Approved")
sm.amend("A", "B", "fix", True)
sm.amend("A", "C", "fix", True)  # Incorrectly succeeds
sm.check_push("C")               # True
```

The second amendment must raise `StateError`. Reloading does not prevent this bypass.

**Test gap:** `test_state_machine.py:211–220` checks chained amendments (`A → B → C`) but misses repeated amendments from the original approval (`A → B`, `A → C`).

## Majors

### M1. Nonconsecutive revision verdicts trigger escalation

**Spec:** §3 — Track consecutive `NeedsRevision` rounds, with the explicit preservation exception during reopened cycles.

**Evidence:** `state_machine.py:216–222`

Outside a reopened cycle, `PendingUnverified` leaves the previous revision count unchanged. Consequently, two nonconsecutive revision verdicts trigger escalation.

```python
for rid, verdict in [
    ("r1", "NeedsRevision"),
    ("r2", "PendingUnverified"),
    ("r3", "NeedsRevision"),
]:
    sm.create_request(rid, "A", "alice")
    sm.record_review(rid, "bob", verdict)

sm.create_request("r4", "A", "alice")  # Incorrectly raises
```

The resulting state has `revision_rounds=2` and `escalation_required=True`. The consecutive count should be one.

**Test gap:** `test_state_machine.py:121–131, 166–192` covers consecutive failures and reopened cycles but misses interrupted revision sequences outside reopening.

### M2. JSON round-trip can collapse distinct accepted identifiers

**Spec:** §§1, 2, 6 — Persistent state, distinct requests, and active-review-only gates after reload.

**Evidence:** `state_machine.py:21–24, 78, 92, 116–126, 435–461`

Python accepts distinct strings representing a Unicode scalar and its explicit surrogate pair. The default JSON encoder serializes both identically, and decoding collapses the corresponding dictionary keys.

```python
sm.create_request("\ud83d\ude00", "A", "alice")
sm.create_request("😀", "B", "alice")
sm.record_review("😀", "bob", "Approved")

sm = ReviewStateMachine(path)
sm.check_merge("A")  # Incorrectly returns True
sm.check_push("A")   # Incorrectly returns True
```

Commit `A` had only a pending request. After reload, its active identifier resolves to the approved review belonging to `B`. Neither gate checks review ownership.

This corruption follows from accepted public API inputs without external modification of the state file.

**Test gap:** `test_state_machine.py:74–97` exercises ordinary identifiers and supersession but misses persistence collisions.

## Minors

### m1. Oversized invalid integers leak `ValueError`

**Spec:** §§1, 2 — Every invalid tier must raise `StateError`.

**Evidence:** `state_machine.py:33–35`

```python
sm.create_request("r1", "A", "alice")
sm.record_review("r1", "bob", "Approved", tier=10**5000)
```

With Python's default integer-string conversion limit enabled, formatting `{tier!r}` raises plain `ValueError` before `StateError` can be constructed.

The same diagnostic pattern appears at lines 41, 174 and 297.

**Test gap:** `test_state_machine.py:53–55` covers ordinary invalid tiers only.

### m2. Batch rollback tests do not fully verify the specified boundaries

**Spec:** §5 — No partial mutation in memory or on disk.

**Evidence:** `test_state_machine.py:245–278`

- Duplicate-ID rollback is checked only in memory at lines 268–269.
- No stale-request batch rollback is exercised.
- A rejected merge alone does not establish that all state remained unchanged.

The implementation's copy-before-commit approach at `state_machine.py:252–272` appears sound for ordinary validation failures. This is a coverage deficiency.

### m3. Symmetric gate regression coverage is incomplete

**Spec:** §6 — Both gates must enforce active-review-only rejection in memory and after reload.

**Evidence:** `test_state_machine.py:88–97, 121–131, 282–309`

The superseded-approval scenario checks only `check_merge`. The suite also lacks a complete rejection matrix for both gates across unknown, pending, revision, unverified and escalated states.

`state_machine.py:456` currently delegates push eligibility to `check_merge`, which provides ordinary-path symmetry.

## Required-Unverified

- **Repeated reopening.** `state_machine.py:308–321` permits another `reopen_once` immediately after renewed escalation. `test_state_machine.py:183–187` explicitly expects this. Section 3 does not unambiguously specify whether a second human reopening decision must be prohibited before clean approval. Clarification is needed before classifying this as a violation.
- **Externally malformed persisted state.** `state_machine.py:81–87` validates only the top-level structure. Deeper corruption can produce native exceptions or inconsistent review references. The specification does not explicitly define recovery or validation requirements for externally modified JSON. M2 is independently established using public API inputs.
- **Filesystem failure handling.** `state_machine.py:90–93` performs directory creation and temporary-file allocation outside its exception handler. Whether arbitrary environmental I/O failures must be translated to `StateError` is unspecified.

## Notes

- The ordinary provider normalization, tier checks, stale-review rejection, strict boolean gates, escalation blocking, unverified resolution and amendment eligibility checks otherwise align with the reviewed clauses.
- Atomic replacement uses a same-directory temporary file and `os.replace` at `state_machine.py:93–99`.
- The review was read-only. I inspected both files and ran targeted in-memory probes, including JSON round-trip checks. I did not execute the filesystem-writing unittest suite.
- Section 7 non-goals were excluded from the findings.

Verdict: NEEDS_REVISION
