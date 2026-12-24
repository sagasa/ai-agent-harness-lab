## Blockers

### B1. JSON persistence can replace a pending commit with an unrelated approval

**Spec:** §1 and §6, lines 6–7 and 54–55.

**Evidence:** `state_machine.py:18–20, 49–50, 59, 67–78, 159–172`.

The implementation accepts distinct Python strings that serialize to identical JSON keys. Reloading silently discards one commit's state, allowing both gates to accept a commit that never received approval.

Minimal counterexample:

```python
a = "\U0001f600"
b = "\ud83d\ude00"
assert a != b

m.create_request("r1", a, "author")
m.create_request("r2", b, "author")
m.record_review("r2", "reviewer", "Approved")

# Before reload, check_merge(a) raises StateError.
m = ReviewStateMachine(path)
m.check_merge(a)  # True
m.check_push(a)   # True
```

Both identifiers satisfy the specified non-empty string requirement. The JSON round trip collapses them into one key. I reproduced the resulting gate bypass in memory using the implementation's JSON serialization.

**Impact:** Persistent state corruption and unauthorized merge/push acceptance.

## Majors

### M1. Amended reviews cannot be addressed through the active-review API

**Spec:** §3, line 27, and §4, lines 36–42.

**Evidence:** `state_machine.py:18–20, 29–35, 127–130, 183–189`.

`amend()` creates an active review whose identifier begins with a space. `active()` strips that space before lookup. Consequently, even the exact persisted active identifier cannot identify the amended review.

```python
m.create_request("r", "c", "a")
m.record_review("r", "b", "Approved")
m.amend("c", "d", "ok", True)

rid = m.state["commits"]["d"]["active"]
assert rid == " d"
m.escalate(rid, "investigate")  # StateError: Unknown review
```

The amended commit remains approved despite a valid escalation attempt directed at its active review.

### M2. An amended review's identifier can escalate an unrelated commit

**Spec:** §3, line 27, and §6, lines 54–55.

**Evidence:** `state_machine.py:29–35, 127–130, 183–189`.

The same identifier mismatch causes cross-commit mutation when the stripped identifier already belongs to another active review.

```python
m.create_request("r", "c", "a")
m.record_review("r", "b", "Approved")
m.create_request("d", "other", "a")
m.amend("c", "d", "ok", True)

m.escalate(" d", "investigate")
```

Observed result:

```python
m.state["commits"]["other"]["escalated"]  # True
m.state["commits"]["d"]["escalated"]      # False
m.check_merge("d")                        # True
```

I reproduced this behavior in memory. The escalation succeeds against the wrong commit while the intended commit remains mergeable.

## Minors

### m1. Amendment tests omit active-review operations on the destination

**Evidence:** `test_state_machine.py:118–128`.

The test verifies destination push approval and amend-depth enforcement, including after reload. It never attempts to escalate the destination or verify that its active identifier resolves to the correct commit. This leaves M1 and M2 undetected.

### m2. Gate tests omit rejection of an escalated approval

**Evidence:** `test_state_machine.py:70–86, 88–116`.

The suite exercises escalation of pending, unverified, and revision states. It does not directly exercise this boundary:

```python
m.record_review("r", "b", "Approved")
m.escalate("r", "investigate")
self.blocked()
```

The implementation currently handles this case correctly at `state_machine.py:159–163`. This is a regression-coverage gap.

### m3. Persistence tests omit identifier round-trip integrity

**Evidence:** `test_state_machine.py:24–38, 58–68, 118–144`.

Reload tests use ordinary ASCII identifiers. None establishes that distinct accepted identifiers retain separate state through serialization, leaving B1 undetected.

## Required-Unverified

- **Repeated `reopen_once` decisions.** `state_machine.py:142–144` permits another reopen after a reopened cycle re-enters escalation. `test_state_machine.py:109–116` explicitly expects this behavior. Section 3's “Single Reopen Rule” could imply a lifetime limit, but line 32 specifies immediate re-escalation without explicitly prohibiting a subsequent human reopen decision. I cannot establish a violation from the wording alone.
- **Unverified-item identity.** `state_machine.py:116, 151–155` strips and deduplicates item identifiers. Sections 2 and 6 require nonblank strings and resolution of currently unresolved items, but do not explicitly define duplicate handling or whitespace-based identity. Whether collapsing `["x", " x "]` into one obligation is permissible remains unspecified.
- **Full filesystem-backed execution.** I reviewed both files and reproduced the identified failure mechanisms in memory. I did not execute the complete unittest suite because its setup creates temporary files, consistent with the instruction to avoid file edits during review.

## Notes

Clause-by-clause assessment of the remaining requirements:

| Specification | Assessment |
|---|---|
| §1 — Core model, persistence, errors | Atomic replacement and transaction staging are present at `state_machine.py:52–64`. Persistence integrity fails B1. |
| §2 — Normalization, tiers, request creation, recording | Required validation, supersession, independence checks, and effective verdict conversion are implemented at lines 66–125. |
| §3 — Escalation and reopening | Revision tracking, reopened-cycle preservation, and approval reset are implemented at lines 23–26 and 120–146. Amended-review escalation fails M1/M2. |
| §4 — Amend rules | Source eligibility, strict verification, destination occupancy, and persistent amend-depth checks are implemented at lines 174–190. Destination identifier handling fails M1/M2. |
| §5 — Atomic batches | Deep-copy staging and deferred persistence at lines 52–64 and 88–96 prevent partial validation mutations. Tests cover rollback at `test_state_machine.py:130–144`. |
| §6 — Resolution and symmetric gates | Active-review checks, evidence validation, approval transitions, and strict tier-0 push permission are implemented at lines 148–172. B1 defeats gate integrity after reload. |
| §7 — Non-goals | Excluded from findings and severity assessment. |

No repository files were edited.

Verdict: NEEDS_REVISION
