## Blockers

### B1. A single approval can authorize unlimited amendments

**Spec:** §4, lines 42–43. At most one amend per approved review.

**Evidence:** `state_machine.py:279–293` checks the source's `amend_depth` but increments only the destination's copy. The original approval remains reusable indefinitely.

**Minimal counterexample:**

```python
sm.create_request("r1", "c1", "a")
sm.record_review("r1", "b", "Approved")
sm.amend("c1", "c2", "first", True)
sm.amend("c1", "c3", "second", True)
assert sm.check_push("c3")
```

The second amendment succeeds and produces another pushable approval. It must raise `StateError`. Reloading preserves the reusable source.

**Test gap:** `test_state_machine.py:230–235` checks chained amendments (`c1 → c2 → c3`) but misses repeated amendments from the same source (`c1 → c2`, `c1 → c3`).

### B2. Human acceptance prematurely clears the reopened restriction

**Spec:** §3, line 32. Only clean approval clears the reopened restriction.

**Evidence:** `state_machine.py:231–238` unconditionally clears `reopened` and resets `revision_rounds`, even when the resulting status is `PendingUnverified`. Lines 176–179 subsequently fail to escalate the next revision.

**Minimal counterexample:**

```python
sm.create_request("r1", "c", "a")
sm.escalate("r1", "manual")
sm.resolve_escalation("c", "reopen_once", "retry")

sm.create_request("r2", "c", "a")
sm.record_review("r2", "b", "NeedsRevision", ["x"])
sm.resolve_escalation("c", "accept_current", "accept")

sm.create_request("r3", "c", "a")
sm.record_review("r3", "b", "NeedsRevision")
```

Expected `escalated=True`. Actual `escalated=False`, `revision_rounds=1`. The commit can receive another request despite never reaching clean approval.

**Test gap:** `test_state_machine.py:193–226` tests human acceptance and reopening separately, missing their interaction.

## Majors

### M1. Nonconsecutive revision rounds trigger escalation

**Spec:** §3, lines 26–27 and 32. Revision rounds are consecutive, with an explicit preservation requirement during reopened cycles.

**Evidence:** `state_machine.py:176–182` resets the counter only on `Approved`. An ordinary `PendingUnverified` verdict preserves the preceding revision count outside a reopened cycle.

**Minimal counterexample:**

```python
for rid, verdict, items in [
    ("r1", "NeedsRevision", None),
    ("r2", "PendingUnverified", ["x"]),
    ("r3", "NeedsRevision", None),
]:
    sm.create_request(rid, "c", "a")
    sm.record_review(rid, "b", verdict, items)
```

Actual `revision_rounds=2`, `escalated=True`. The intervening recorded verdict breaks the consecutive sequence. No reopened restriction applies.

**Test gap:** `test_state_machine.py:160–169,206–226` omits interrupted revision sequences outside reopening.

### M2. JSON round-tripping can collapse distinct identifiers and corrupt active reviews

**Spec:** §1, line 6, §2, lines 13–15, and §6, line 55.

**Evidence:** `state_machine.py:21–24,62–68,76,124–145` accepts distinct Python strings that serialize to identical JSON object keys. Loading silently discards one entry. The gate at lines 305–310 trusts the resulting review mapping.

**Minimal counterexample:**

```python
sm.create_request("😀", "c1", "a")
sm.create_request("\ud83d\ude00", "c2", "a")
sm.record_review("😀", "b", "Approved")
sm = ReviewStateMachine(path)
```

The two review IDs are unequal Python strings, but both serialize as the same escaped JSON key. After reload, one review disappears and `check_merge("c2")` raises `KeyError` instead of `StateError`.

The same collision is reproducible with commit identifiers. This requires unusual but accepted string inputs.

**Test gap:** `test_state_machine.py:29–36,58–66` covers ordinary persistence and duplicate IDs without testing serialization collisions.

## Minors

### m1. Mixed-type unknown batch keys leak `TypeError`

**Spec:** §1, line 7, and §5, line 47. Invalid batch arguments must raise `StateError`.

**Evidence:** `state_machine.py:203–205` calls `sorted(extra)` before constructing `StateError`. Integer and string keys cannot be ordered together.

**Minimal counterexample:**

```python
sm.record_batch([{
    "review_id": "r1",
    "reviewer_provider": "b",
    "verdict": "Approved",
    "extra": 1,
    0: 2,
}])
```

Actual `TypeError`. Expected `StateError`. The draft is still discarded, so this finding concerns exception handling only.

**Test gap:** `test_state_machine.py:259–276` omits malformed mixed-type keys.

## Required-Unverified

- **Repeated `reopen_once` decisions.** `state_machine.py:227–240` permits another `reopen_once` after re-escalation. Section 3 specifies continued immediate escalation during reopening but does not explicitly require rejection of a second reopening decision. The intended decision limit needs clarification.
- **Previously corrupted JSON.** `state_machine.py:62–68` validates only the top-level dictionaries. Malformed JSON or inconsistent nested records can produce native exceptions. The specification does not explicitly define recovery or validation requirements for externally corrupted files.
- **Physical persistence verification.** Atomic replacement and draft isolation are present at `state_machine.py:71–93`. I inspected these paths and exercised counterexamples in memory, including JSON round-tripping. I did not run the filesystem-writing unittest suite because the review prohibits file edits.

## Notes

- **§1:** Standard-library implementation, `StateError(ValueError)`, temporary-file replacement, and copy-before-save mutation are present.
- **§2:** Provider normalization, tier validation, verdict restrictions, unresolved-item validation, supersession, duplicate recording protection, and provider independence checks are implemented.
- **§3:** Ordinary automatic escalation, manual escalation, and reopened-cycle enforcement are present, subject to B2 and M1.
- **§4:** Strict verification, destination checks, self-audit restrictions, human-override restrictions, and chained-amend rejection are present. B1 defeats the per-approval limit.
- **§5:** Draft isolation protects against partial batch mutations. Existing rollback tests cover duplicate IDs, invalid tiers, and missing keys, but omit a stale second item.
- **§6:** Both gates share active-review validation. Strict tier-zero push authorization and final-item resolution are implemented, subject to the persistence issue in M2.
- **§7:** Explicit non-goals were excluded from severity findings.

No files were edited.

Verdict: NEEDS_REVISION
