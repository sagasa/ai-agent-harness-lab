## Blockers

### B1. One approved review can authorize unlimited amendments

**Spec:** §4.5 — At most one amend per approved review.

**Evidence:** `state_machine.py:284–297`

The implementation checks the source review’s `amend_depth` but increments only the copied review’s depth. The original approval remains reusable indefinitely.

**Minimal counterexample**
```python
sm.create_request("r1", "c1", "a")
sm.record_review("r1", "b", "Approved")
sm.amend("c1", "c2", "first", True)
sm.amend("c1", "c3", "second", True)  # Incorrectly succeeds
sm.check_push("c3")                    # True
```

The second amendment must raise `StateError`. This bypass also survives persistence because the original review retains depth zero.

**Test gap:** `test_state_machine.py:198–203` checks chained amendments from `c2`, but never repeated amendments from `c1`.

### B2. Repeated `reopen_once` decisions bypass the single-reopen restriction

**Spec:** §3 — A single reopened review cycle, with the restriction cleared only by approval with zero unresolved items.

**Evidence:** `state_machine.py:182–186, 235–248`

A reopened review that receives `NeedsRevision` correctly re-enters escalation. However, `resolve_escalation` unconditionally accepts another `reopen_once`, even while `reopened` remains `True`.

**Minimal counterexample**
```python
sm.create_request("r1", "c1", "a")
sm.escalate("r1", "manual")
sm.resolve_escalation("c1", "reopen_once", "first")
sm.create_request("r2", "c1", "a")
sm.record_review("r2", "b", "NeedsRevision")
sm.resolve_escalation("c1", "reopen_once", "second")  # Accepted
sm.create_request("r3", "c1", "a")                    # Accepted
```

No qualifying approval occurred between the two reopen decisions. The cycle can be repeated indefinitely.

**Test gap:** `test_state_machine.py:176–194` verifies re-escalation and clearing after approval, but never attempts a second reopen before approval.

### B3. JSON round-trip can transfer an approval to a different commit

**Spec:** §§1, 2, 6 — Persistence must preserve state, and both gates must evaluate only the commit’s own active review after reload.

**Evidence:** `state_machine.py:16–19, 38–44, 52, 137–152, 301–314`

Two distinct accepted Python strings can serialize to the same JSON identifier. JSON decoding then collapses the review entries. The gate trusts the resulting active-review lookup without verifying that the review belongs to the requested commit.

**Minimal counterexample**
```python
sm.create_request("\ud83d\ude00", "pending", "a")
sm.create_request("\U0001f600", "passed", "a")
sm.record_review("\U0001f600", "b", "Approved")

sm = ReviewStateMachine(path)
sm.check_merge("pending")  # Incorrectly returns True
sm.check_push("pending")   # Incorrectly returns True
```

The first identifier contains two surrogate code points. The second contains one Unicode scalar. They are distinct Python strings, but the default JSON encoder produces identical escaped representations.

The pending commit consequently inherits the other commit’s approval after reload. This requires no external file modification.

**Test gap:** `test_state_machine.py:27–32, 65–72` does not exercise identifier preservation across JSON serialization.

## Majors

### M1. Nonconsecutive revision rounds trigger escalation

**Spec:** §3 — Track consecutive `NeedsRevision` rounds per commit.

**Evidence:** `state_machine.py:125–128, 182–190`

The revision counter resets only upon approval. An intervening `PendingUnverified` verdict outside a reopened cycle leaves the previous revision count intact.

**Minimal counterexample**
```python
for rid, verdict in [
    ("r1", "NeedsRevision"),
    ("r2", "PendingUnverified"),
    ("r3", "NeedsRevision"),
]:
    sm.create_request(rid, "c1", "a")
    sm.record_review(rid, "b", verdict)
```

| After review | Expected rounds | Actual rounds |
|---|---:|---:|
| `r1` | 1 | 1 |
| `r2` | 0 | 1 |
| `r3` | 1 | 2 |

The resulting status is `EscalationRequired` instead of `NeedsRevision`.

The explicit counter-preservation exception applies during a reopened cycle. This example never enters one.

**Test gap:** `test_state_machine.py:128–140, 176–194` covers consecutive failures and reopened cycles, but omits interrupted ordinary revision sequences.

## Minors

### m1. Gate symmetry and reload coverage are incomplete

**Spec:** §6.

**Evidence:** `test_state_machine.py:65–72, 99–108, 110–124, 134–140, 274–284`

Several required gate combinations are untested.

| Scenario | Missing direct coverage |
|---|---|
| Unknown commit | Push rejection |
| `NeedsRevision` | Merge rejection |
| `PendingUnverified` | Push rejection |
| `EscalationRequired` | Push rejection |
| Superseded approval | Push before reload and merge after reload |
| Tier-zero approval | Successful explicit override after reload |

The ordinary gate implementation shares `_check` at `state_machine.py:301–324`, which reduces the likelihood of divergence. These are regression-coverage gaps.

### m2. Batch rollback tests check only a subset of in-memory state

**Spec:** §5 — Neither disk nor in-memory state may reflect partial mutation.

**Evidence:** `test_state_machine.py:245–271`

The tests compare disk contents and selected statuses. They do not assert complete in-memory equality, including `recorded`, reviewer metadata, unresolved items, revision counters, and escalation flags.

A useful counterexample for regression testing is a batch whose first item triggers escalation and whose second item has an invalid verdict. Both review and commit metadata must remain unchanged.

The snapshot rollback at `state_machine.py:63–71` appears to satisfy this requirement for ordinary inputs.

## Required-Unverified

These behaviors warrant clarification before being classified as additional violations.

- **Reopening an already approved review.** `state_machine.py:218–248, 301–314` permits an approved review to be manually escalated and reopened, after which both gates immediately pass using the existing approval. §3 does not explicitly state whether reopening must invalidate an existing approval before a replacement request is created.
- **Recording after a pending review receives human acceptance.** `state_machine.py:148–150, 164–167, 240–246` leaves `recorded=False` when `accept_current` approves an unrecorded pending request. A subsequent `record_review` can overwrite its effective verdict. The specification does not explicitly define whether human acceptance consumes the recording opportunity.
- **Malformed pre-existing JSON.** `state_machine.py:38–44` validates only the outer dictionaries. Invalid JSON can propagate `JSONDecodeError`, and malformed nested records can produce `KeyError` or inconsistent gate results. §1 does not define a complete corruption-handling contract for externally malformed files. B3 is independently established using valid API operations.
- **Duplicate unresolved item identifiers.** `state_machine.py:113–123, 257–262` preserves duplicates and removes one occurrence per resolution. The specification does not define whether unresolved identifiers have set or multiset semantics.

## Notes

- **§1:** Standard-library implementation, `StateError` inheritance, atomic replacement, and transaction rollback are present at `state_machine.py:1–13, 47–71`.
- **§2:** Ordinary provider normalization, tier validation, duplicate rejection, supersession, stale-review rejection, and verdict validation are implemented at `state_machine.py:16–25, 82–89, 107–123, 131–190`.
- **§3:** Immediate re-escalation during reopened cycles and restriction clearing on clean approval are implemented at `state_machine.py:125–128, 182–190`.
- **§4:** Strict verification, destination checks, self-audit exclusion, human-override exclusion, and chained-amend rejection are present at `state_machine.py:266–297`. B1 concerns reuse of the original approval.
- **§5:** Batch validation and transactional execution are present at `state_machine.py:197–216`.
- **§6:** Ordinary unresolved-item resolution, shared gate validation, and strict tier-zero push override are implemented at `state_machine.py:252–264, 301–324`.
- **§7:** Explicit non-goals were excluded from findings.

I reproduced B1, B2, and M1 in memory and B3 through an in-memory JSON round-trip using the implementation’s serialization settings. I did not run the filesystem-writing unittest suite or modify any files.

Verdict: NEEDS_REVISION
