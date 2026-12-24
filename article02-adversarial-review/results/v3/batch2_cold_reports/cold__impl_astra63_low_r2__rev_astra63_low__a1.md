## Blockers

### B1. JSON persistence can transfer approval between distinct commit identifiers

**Spec:** `EXP3_SPEC.md:6,13–15,54–55`  
**Evidence:** `state_machine.py:19–21,43–44,50,56–59,71–82,166–179`

The implementation accepts distinct Python strings that become identical after JSON serialization and deserialization. This can overwrite a pending commit with another commit’s approval.

**Minimal counterexample**

```python
a = "\U0001f600"
b = "\ud83d\ude00"
assert a != b

m.create_request("r", a, "A")
m.create_request("s", b, "A")
m.record_review("s", "B", "Approved")

m.check_merge(a)  # StateError, correctly

m = ReviewStateMachine(path)
m.check_merge(a)  # True, incorrectly
m.check_push(a)   # True, incorrectly
```

Both dictionary keys serialize to the same JSON escape sequence. Deserialization retains the latter entry, destroying the original active-review mapping.

I reproduced the collision and incorrect merge acceptance using an in-memory JSON round trip.

The specification permits any nonblank string as a commit identifier. It does not restrict identifiers to hexadecimal characters.

**Test gap:** `test_state_machine.py:28–51` tests invalid and duplicate identifiers but never verifies preservation of distinct identifiers across serialization.

## Majors

### M1. Unverified item identifiers are silently normalized and collapsed

**Spec:** `EXP3_SPEC.md:18,23,51–55`  
**Evidence:** `state_machine.py:19–21,104–107,158–164`

The implementation strips each unresolved item identifier and deduplicates the resulting strings. Resolution also strips the supplied identifier.

The specification requires nonblank strings but does not prescribe normalization of item identifiers.

**Minimal counterexample**

```python
m.create_request("r", "c", "A")
m.record_review("r", "B", "Approved", ["x", " x "])

m.resolve_unverified("r", "x", "evidence")
m.check_merge("c")  # True
m.check_push("c")   # True
```

Two distinct supplied identifiers become one unresolved item. A single resolution consequently authorizes both gates. I reproduced the incorrect push acceptance in memory.

A smaller boundary example also demonstrates the identity problem.

```python
m.record_review("r", "B", "Approved", ["x"])
m.resolve_unverified("r", " x ", "evidence")  # Accepted
```

The supplied `" x "` identifier was never recorded.

**Test gap:** `test_state_machine.py:40–41,62–78` covers whitespace-only elements and repeated resolution but misses distinct whitespace-bearing identifiers and resolution using an unrecorded spelling.

## Minors

### m1. Batch rollback tests do not verify complete in-memory restoration

**Spec:** `EXP3_SPEC.md:46–47`  
**Evidence:** `test_state_machine.py:101–111`

The test compares complete disk bytes but verifies in-memory rollback only through `blocked()` for commit `"c"`.

A defective rollback that retained a changed reviewer, tier, revision counter, or escalation flag while leaving the commit blocked could pass these assertions.

The implementation’s transaction mechanism at `state_machine.py:24–36` appears to restore the complete prior state. This is a coverage deficiency, with no demonstrated batch rollback failure.

### m2. Reopen tests do not directly establish revision-counter preservation

**Spec:** `EXP3_SPEC.md:26–32`  
**Evidence:** `test_state_machine.py:80–99`

The test establishes immediate re-escalation after reopening and reloading. It does not independently establish that `revision_rounds` survives a reopened `PendingUnverified` transition and supersession.

A mutation resetting the counter at `state_machine.py:115–116` could remain undetected because the separate `reopened` flag at line 110 independently triggers escalation.

### m3. Escalation gate tests lack an otherwise-approved active review

**Spec:** `EXP3_SPEC.md:27–31,54–55`  
**Evidence:** `test_state_machine.py:62–78,80–99`

The covered escalation scenarios already have other reasons to reject the gates. They do not isolate the escalation condition.

A missing escalation check at `state_machine.py:168` could therefore escape detection.

The missing regression sequence is approval, manual escalation, rejection by both gates, reload, and repeated rejection.

## Required-Unverified

### R1. Tier-1 independence validation with different providers

**Spec:** `EXP3_SPEC.md:21`  
**Evidence:** `state_machine.py:97–99`; `test_state_machine.py:44–46`

```python
m.record_review("r", "B", "Approved",
                tier=1, independent_session=1)
```

With author `"A"`, this succeeds. The strict boolean check executes only when providers match.

The specification associates independence with same-provider reviews, while its parenthetical wording could also require unconditional rejection of non-boolean tier-1 arguments. The intended scope requires clarification before classifying this acceptance as a violation.

### R2. Repeated human authorization of reopening

**Spec:** `EXP3_SPEC.md:25–32`  
**Evidence:** `state_machine.py:137–147`; `test_state_machine.py:80–91`

Repeated `reopen_once` decisions are accepted following successive escalations, even without an intervening approval.

The specification clearly requires immediate re-escalation on another `NeedsRevision`, which the implementation enforces. It does not explicitly prohibit a human from authorizing another reopened cycle after that re-escalation. The existing test deliberately exercises repeated authorization.

I would not classify this as a confirmed violation without an explicit lifetime limit.

## Notes

### Clause coverage

| Specification | Assessment |
|---|---|
| §1 Core model and persistence | Atomic replacement implemented. B1 violates persistence fidelity. |
| §2 Provider normalization and tiers | Provider normalization, tier checks, stale rejection, duplicate rejection and effective verdict handling implemented. See M1 and R1. |
| §3 Escalation and reopening | Threshold escalation, manual escalation, override and persisted reopen restriction implemented. See m2 and R2. |
| §4 Amend rules | Approval eligibility, strict verification, destination exclusion, override exclusion and persisted depth restrictions implemented. |
| §5 Atomic batches | Copy-on-write rollback and single-save execution implemented. See m1. |
| §6 Resolution and symmetric gates | Shared active-review checks and strict tier-0 push permission implemented. B1 and M1 expose invalid acceptance paths. See m3. |
| §7 Non-goals | Excluded from findings as requested. |

The review was read-only. I inspected both source files and the complete specification, and executed targeted in-memory counterexamples with bytecode generation disabled. I did not execute the file-writing unittest suite or modify any files.

Verdict: NEEDS_REVISION
