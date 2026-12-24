## Blockers

### B1. One approved review can authorize unlimited amendments

**Spec §4(5)** — At most one amend per approved review.

**Evidence:** `state_machine.py:375–377, 399–415`; `test_state_machine.py:213–223`.

The implementation increments `amend_depth` on the destination review only. The source remains eligible for additional amendments indefinitely.

**Minimal counterexample:**

```python
sm.create_request("r1", "c1", "a")
sm.record_review("r1", "b", "Approved")
sm.amend("c1", "c2", "first", True)
sm.amend("c1", "c3", "second", True)
sm.check_push("c3")
```

- Expected: Second amendment raises `StateError`.
- Actual: Both amendments succeed, and `check_push("c3")` returns `True`.

The existing test rejects chaining `c1 → c2 → c3` but misses branching `c1 → c2` and `c1 → c3`. Reloading preserves the defect because the source review remains unchanged.

### B2. Unresolved human acceptance clears the single-reopen restriction

**Spec §3** — Only reaching `Approved` with zero unresolved items clears the reopened restriction.

**Evidence:** `state_machine.py:220–227, 317–329`; `test_state_machine.py:145–194`.

Line 319 unconditionally clears `reopened_once` before determining whether human acceptance actually produces `Approved`.

**Minimal counterexample:**

```python
sm.create_request("r1", "c1", "a")
sm.escalate("r1", "manual")
sm.resolve_escalation("c1", "reopen_once", "retry")
sm.record_review("r1", "b", "Approved", ["u"])

sm.escalate("r1", "manual again")
sm.resolve_escalation("c1", "accept_current", "override")

sm.create_request("r2", "c1", "a")
sm.record_review("r2", "b", "NeedsRevision")
sm.create_request("r3", "c1", "a")
```

- Expected: `r2` immediately triggers escalation, and creating `r3` raises `StateError`.
- Actual: Creating `r3` succeeds. The commit has one revision round and `escalation_required=False`.

No approval with zero unresolved items occurred. The restriction was nevertheless discarded.

The existing tests exercise human acceptance and reopening separately, missing their interaction.

## Majors

### M1. Nonconsecutive revision verdicts trigger automatic escalation

**Spec §3** — Track consecutive `NeedsRevision` rounds per commit.

**Evidence:** `state_machine.py:220–227`; `test_state_machine.py:130–143, 178–194`.

The counter resets on `Approved` but remains unchanged on ordinary `PendingUnverified` verdicts outside a reopened cycle.

**Minimal counterexample:**

```python
sm.create_request("r1", "c1", "a")
sm.record_review("r1", "b", "NeedsRevision")

sm.create_request("r2", "c1", "a")
sm.record_review("r2", "b", "PendingUnverified", ["u"])

sm.create_request("r3", "c1", "a")
sm.record_review("r3", "b", "NeedsRevision")

sm.create_request("r4", "c1", "a")
```

- Expected: The intervening verdict breaks the consecutive sequence. Creating `r4` succeeds.
- Actual: `revision_rounds` reaches 2, triggering escalation and rejecting `r4`.

The explicit counter-preservation exception applies during a reopened cycle. This example never enters one.

### M2. JSON persistence can collapse distinct identifiers and corrupt state

**Spec §§1, 2, 6** — Persist state, preserve distinct requests, and evaluate the current active review after reload.

**Evidence:** `state_machine.py:21–24, 76–88, 101, 117–120, 158–162, 458–469`.

The string validator accepts distinct Python strings that the default JSON encoder and decoder collapse into the same identifier.

**Minimal counterexample:**

```python
scalar = "\U0001f600"
surrogates = "\ud83d\ude00"

assert scalar != surrogates

sm.create_request("r1", scalar, "a")
sm.record_review("r1", "b", "Approved")
sm.create_request("r2", surrogates, "a")

sm = ReviewStateMachine(path)
```

- Expected: Both commit records survive independently.
- Actual: The JSON round trip collapses the two commit keys into one. The pending commit record disappears.

I reproduced this collision using the implementation's JSON serialization settings. It requires unusual input, but both identifiers satisfy the specified non-empty-string validation. No external modification of the persisted state is necessary.

## Minors

### m1. Extremely large invalid integers escape the `StateError` contract

**Spec §§1, 2, 5** — Invalid tiers must raise `StateError`, including during batch validation.

**Evidence:** `state_machine.py:36–39, 177–180, 266–274`; `test_state_machine.py:85–89`.

```python
sm.create_request("r1", "c1", "a")
sm.record_review("r1", "b", "Approved", tier=10**5000)
```

On the available Python runtime, formatting `tier!r` exceeds Python's integer-to-string conversion limit and raises plain `ValueError` before `StateError` can be constructed.

The same defect applies to invalid verdicts and escalation decisions formatted at lines 178 and 305.

### m2. Batch rollback tests omit required failure combinations

**Spec §5**

**Evidence:** `test_state_machine.py:249–283`.

The tests cover a provider failure and a duplicate review ID, but:

- The duplicate-ID case checks only in-memory rollback before the next successful write.
- No stale-request rollback case exists.
- No malformed-item or missing-required-key rollback case exists.
- No test verifies rollback of revision counters or escalation flags changed by an earlier batch item.

The implementation's working-copy approach at `state_machine.py:258–278` appears sound for these cases. This finding concerns regression coverage.

### m3. Resolution and gate rejection coverage is incomplete

**Spec §6**

**Evidence:** `test_state_machine.py:68–83, 145–176, 285–304`.

The suite omits direct checks for several required rejection paths:

- Unknown or superseded review IDs passed to `resolve_unverified`.
- Unknown or already-resolved item IDs.
- Empty and whitespace-only evidence.
- Partial resolution of multiple outstanding items.
- Both gates rejecting `NeedsRevision` and `EscalationRequired`, including after reload.

The implementation contains corresponding checks at `state_machine.py:418–478`. These are missing tests, with no independently established implementation failure in those specific paths.

## Required-Unverified

- **Disk-backed execution.** The supplied `unittest` suite creates temporary files. I did not execute it because of the no-file-edits instruction. Counterexamples were exercised with persistence disabled or through in-memory JSON round trips. Actual filesystem replacement and reload behavior were reviewed statically.
- **Externally malformed persisted state.** `state_machine.py:82–88` validates only the top-level dictionaries. Lines 458–469 trust the selected review without checking its commit ownership. A malformed persisted mapping could therefore authorize another commit's approval. The specification does not explicitly establish a recovery or validation contract for externally corrupted JSON, so I have not classified this as a confirmed blocker.
- **Reopening an already-approved review.** At `state_machine.py:327–330`, `reopen_once` preserves the existing active review's status. A manually escalated approval can consequently pass both gates immediately after reopening. Section 3 leaves ambiguous whether a fresh review must occur before those gates may pass.

## Notes

The remaining clauses received the following static assessment.

| Specification | Assessment |
|---|---|
| §1 — Core model and persistence | Atomic temporary-file replacement implemented at `state_machine.py:90–110`. Exceptions and identifier fidelity have the defects described above. |
| §2 — Normalization and tiers | Provider normalization, ordinary tier validation, supersession, duplicate rejection, verdict validation and effective status handling are implemented at lines 21–55 and 112–218. |
| §3 — Escalation | Ordinary automatic escalation and manual escalation checks are present. B2 and M1 violate lifecycle invariants. |
| §4 — Amend | Source eligibility, strict verification, target eligibility and chained-amend rejection are implemented at lines 343–377. B1 bypasses the per-review limit. |
| §5 — Atomic batches | Working-copy validation and deferred publication are implemented at lines 254–279. No ordinary partial-mutation path was identified. |
| §6 — Resolution and gates | Active-review selection, unresolved-item rejection, final-item approval and strict tier-0 push authorization are implemented at lines 418–479. Persistence fidelity remains affected by M2. |
| §7 — Explicit non-goals | Excluded from findings. |

No files were edited during this review.

Verdict: NEEDS_REVISION
