## Blockers

### B1. Historical approvals authorize pushes after reload or rollback

**Evidence:** `index.py:25–30`, `ledger.py:180–182, 387–393, 402–407`  
**Violates:** `SPEC.md:48–51`

`CommitIndex.rebuild()` caches every qualifying historical approval without checking the commit's active request. `check_push()` trusts that cache, whereas `check_merge()` reads the active record.

Minimal counterexample, using distinct valid 40-character SHAs `A`, `B`, and `C` throughout this report:

```python
L.create_request("r1", A, "alice")
L.record_review("r1", "bob", "Approved")
L.create_request("r2", A, "alice")
L.record_review("r2", "bob", "NeedsRevision")

L = ReviewLedger(path)
L.check_merge(A)[0]  # False
L.check_push(A)[0]   # True — historical r1
```

The same bypass occurs without restarting. Attempting a duplicate recording on `r2` raises `LedgerError` and triggers an index rebuild, resurrecting `r1`.

**Impact:** A rejected or pending commit can pass the push gate. Even a failed operation can change authorization.

### B2. Protected-path normalization occurs after the policy decision

**Evidence:** `ledger.py:55–57, 75–76, 116–122`, `policy.py:16–24`, `models.py:33–39`  
**Violates:** `SPEC.md:14, 19`

Protection is calculated from raw paths. The normalized paths are subsequently stored alongside the incorrect protection flag.

```python
L.create_request("r1", A, "alice", ["src/../security/key.py"])
L.record_review("r1", "alice", "Approved", tier=1)
L.check_push(A)[0]  # True
```

The request contains `changed_paths=["security/key.py"]` and `protected=False`.

`"./auth/token.py"` and `"src/../infra/deploy.py"` produce the same bypass. Conversely, `"security/../src/app.py"` is incorrectly classified as protected.

**Impact:** Same-provider reviewers can approve protected changes despite the explicit independence requirement.

### B3. Resolving a superseded review can authorize an immediate push

**Evidence:** `ledger.py:226–241`, `index.py:51–56`, `ledger.py:402–407`  
**Violates:** `SPEC.md:45, 50`

`_apply_resolve_one()` never checks the commit's active request. It updates the historical record and publishes it to the approval cache.

```python
L.create_request("r1", A, "alice")
L.record_review("r1", "bob", "Approved", ["U1"])
L.create_request("r2", A, "alice")

L.resolve_unverified("r1", "U1", "verified")
L.check_merge(A)[0]  # False
L.check_push(A)[0]   # True
```

This works through `record_batch()` as well, because it calls the same helper.

**Impact:** A stale review can bypass the active review requirement immediately, without reload or rollback.

### B4. Amend depth disappears during persistence

**Evidence:** `ledger.py:140, 365, 372`, `storage.py:32–38, 64`, `policy.py:77–78`  
**Violates:** `SPEC.md:37`

The amend restriction depends on `_amend_depth`. Persistence recursively removes underscore-prefixed keys, and the eligibility check treats a missing depth as zero.

```python
L.create_request("r1", A, "alice")
L.record_review("r1", "bob", "Approved")
L.amend(A, B, "First amend", True)

L = ReviewLedger(path)
L.amend(B, C, "Second amend", True)  # Succeeds
L.check_push(C)[0]                  # True
```

**Impact:** Reloading between amendments permits an arbitrarily long chain of inherited approvals.

### B5. Failed batches corrupt existing nested review data

**Evidence:** `storage.py:22–29`, `ledger.py:189, 196–202, 215–224, 235–239`  
**Violates:** `SPEC.md:40`

`clone_state()` copies record dictionaries shallowly. Both snapshots share the same `required_unverified` and `resolved_unverified` lists. Resolution mutates those lists in place.

```python
L.create_request("r1", A, "alice")
L.record_review("r1", "bob", "Approved", ["U1"])

L.record_batch([
    {"op": "resolve", "review_id": "r1",
     "item_id": "U1", "evidence": "verified"},
    {"op": "invalid"},
])  # LedgerError
```

After catching the exception:

| Field | In memory | Reloaded from disk |
|---|---|---|
| `status` | `PendingUnverified` | `PendingUnverified` |
| `required_unverified` | `[]` | `["U1"]` |
| `resolved_unverified` | Contains U1 evidence | `[]` |

The in-memory record cannot resolve `U1` again because the item has disappeared. A subsequent successful save persists the corruption.

**Impact:** Batch atomicity fails, leaving contradictory state that can become permanent.

### B6. Unverified approval clears the single-reopen restriction

**Evidence:** `ledger.py:125–127, 143–152, 287–294`  
**Violates:** `SPEC.md:29`

Every status other than `NeedsRevision` resets both `revision_rounds` and `reopen_pending`, including `PendingUnverified`.

```python
for rid in ("r1", "r2"):
    L.create_request(rid, A, "alice")
    L.record_review(rid, "bob", "NeedsRevision")

L.resolve_escalation(A, "reopen_once", "Final retry")
L.create_request("r3", A, "alice")
L.record_review("r3", "bob", "Approved", ["U1"])
L.create_request("r4", A, "alice")
L.record_review("r4", "bob", "NeedsRevision")
```

Expected status is `EscalationRequired`. Actual status is `NeedsRevision`, and another request is permitted.

**Impact:** The explicitly prohibited extra rejection round is granted. Repeating unverified approvals can repeatedly reset the escalation counter.

### B7. Ambiguous SHA prefixes silently select the first commit

**Evidence:** `index.py:37–45`, `ledger.py:381, 396`  
**Violates:** `SPEC.md:49`

The resolver returns the first matching SHA without checking whether another match exists.

```python
A = "abcdef0" + "1" * 33
B = "abcdef0" + "2" * 33

L.create_request("r1", A, "alice")
L.record_review("r1", "bob", "Approved")
L.create_request("r2", B, "alice")

L.check_merge("abcdef0")[0]  # True
L.check_push("abcdef0")[0]   # True
```

Both calls must raise `LedgerError`.

The same resolver is used by `resolve_escalation()` and `amend()` at `ledger.py:278, 322`, extending the ambiguity to state-changing operations.

**Impact:** Authorization can be evaluated against the wrong commit.

## Majors

### M1. Boolean tiers are accepted as integers

**Evidence:** `policy.py:9–13, 35, 48–57`  
**Violates:** `SPEC.md:10`

Python's `bool` subclasses `int`. The current validation accepts both boolean values and converts them into ordinary integers.

```python
L.create_request("r1", A, "alice")
L.record_review("r1", "alice", "Approved", tier=True)
# Accepted as tier 1
```

`tier=False` is accepted as tier 0. Other integer subclasses also satisfy the check despite the exact-integer requirement.

### M2. Resolution is permitted during escalation

**Evidence:** `ledger.py:226–241, 263–268, 304–307`  
**Violates:** `SPEC.md:45`

The resolution helper never checks `cstate["escalated"]`.

```python
L.create_request("r1", A, "alice")
L.record_review("r1", "bob", "Approved", ["U1"])
L.escalate("r1", "Dispute")
L.resolve_unverified("r1", "U1", "verified")  # Succeeds
L.resolve_escalation(A, "accept_current", "Accepted")
```

The final record becomes `Approved` because the prohibited resolution removed the outstanding item during escalation.

The gates correctly remain blocked while escalation is active. The defect is the unauthorized state mutation and its effect on subsequent acceptance.

### M3. `required_unverified` accepts invalid container types

**Evidence:** `models.py:50–63`, `ledger.py:124–127`  
**Violates:** `SPEC.md:43`

The validator iterates arbitrary values without requiring a list or tuple.

```python
L.create_request("r1", A, "alice")
L.record_review("r1", "bob", "Approved", "U1")
```

Actual stored items are `["U", "1"]`. The required result is `LedgerError`.

Additional accepted inputs include dictionaries, sets, and generators. An empty string is especially problematic because it produces an empty list and an immediately approved review.

### M4. Persistence silently deletes valid underscore-prefixed review IDs

**Evidence:** `models.py:66–69`, `ledger.py:51, 79–82, 154`, `storage.py:32–38, 64`  
**Violates:** `SPEC.md:5, 12, 50`

The transient-key filter applies recursively to user-controlled dictionary keys, including review IDs.

```python
L.create_request("_r1", A, "alice")
L.record_review("_r1", "bob", "Approved")
L.check_merge(A)[0]  # True

L = ReviewLedger(path)
L.check_merge(A)[0]  # False
```

Both request and record entries disappear. The commit retains `active_request_id="_r1"` because that identifier is stored as a value.

Creating a subsequent request for `A` accesses the missing request at `ledger.py:68` and raises `KeyError`.

**Impact:** Valid API operations generate a ledger that cannot reconstruct its own state.

### M5. A single approved source review can be amended repeatedly

**Evidence:** `ledger.py:327–341, 352–374`, `policy.py:77–78`  
**Violates:** `SPEC.md:37`

Only the destination record receives an incremented amend depth. The source remains eligible indefinitely.

```python
L.create_request("r1", A, "alice")
L.record_review("r1", "bob", "Approved")
L.amend(A, B, "First amend", True)
L.amend(A, C, "Second amend", True)  # Succeeds
```

Assume `B` and `C` have distinct first 12 characters.

This violates the stated maximum of one amend **per approved review**, independently of the reload defect in B4.

### M6. An explicit invalid tier-0 override can authorize push

**Evidence:** `ledger.py:395, 405–407`  
**Violates:** `SPEC.md:20, 51`

The override uses ordinary truthiness.

```python
L.create_request("r1", A, "alice")
L.record_review("r1", "alice", "Approved", tier=0)
L.check_push(A, allow_tier0="false")[0]  # True
```

Even the string `"false"` enables the override. The implementation permits values other than the specified `True` to authorize a self-audit push.

## Minors

### m1. Invalid inputs leak built-in exceptions

**Evidence:** `ledger.py:55–57, 100`, `policy.py:20–22`, `models.py:56`  
**Violates:** `SPEC.md:6`

Examples, using an otherwise valid pending request where applicable:

| Input | Actual exception |
|---|---|
| `create_request("r1", A, "alice", [None])` | `AttributeError` |
| `create_request("r1", A, "alice", 42)` | `TypeError` |
| `record_review("r1", "bob", [])` | `TypeError` |
| `record_review("r1", "bob", "Approved", 42)` | `TypeError` |

All should raise `LedgerError`. Protected-path classification runs before path validation, and verdict membership is evaluated against a `frozenset` before checking the input type.

### m2. SHA validation accepts references longer than 40 characters

**Evidence:** `models.py:24–30`, `ledger.py:52, 323`, `index.py:39–44`  
**Violates:** `SPEC.md:49`

```python
sha = "a" * 41
L.create_request("r1", sha, "alice")
L.record_review("r1", "bob", "Approved")
L.check_merge(sha)[0]  # True
```

A 41-character identifier is neither a full 40-character SHA nor a prefix of one.

## Required-Unverified

These behaviors warrant clarification or additional evidence before being treated as independent release-blocking violations.

- **Amending onto an existing active target.** `ledger.py:335–371` replaces the target's active request without superseding a previous pending request and permits replacing a rejected review. Section 4 does not explicitly define target eligibility or replacement semantics.
- **Escalating a stale review.** `ledger.py:257–268` accepts historical review IDs, changes their statuses, and escalates the associated commit. Section 3 does not explicitly restrict manual escalation to active IDs.
- **Accepting an escalated request without a recorded verdict.** `ledger.py:254–271` permits escalation of an unrecorded request, while `ledger.py:296–299` rejects `accept_current` in that state. The specification does not define how reviewer and tier metadata should be supplied in this case.
- **Short SHA registration.** `models.py:24–30` and `ledger.py:52, 323` allow prefixes as persistent commit identities. The specification explicitly permits prefixes for gate lookup but does not clearly define their validity for request creation and amend destinations.
- **Filesystem failure recovery.** Shallow snapshots also share commit history lists at `storage.py:26–28`, which are mutated at `ledger.py:81, 371`. A failed save can therefore leave history mutations in memory. Section 5 explicitly guarantees validation-failure atomicity for batches, but broader write-failure transaction semantics are unspecified.

## Notes

### Test coverage assessment

The baseline tests exercise several correct paths but miss critical state transitions and module boundaries.

| Existing coverage | Missing regression |
|---|---|
| `test_ledger.py:32–36` | Ambiguous prefixes |
| `test_ledger.py:43–52` | Protected paths after POSIX normalization |
| `test_ledger.py:59–64` | Boolean tiers and truthy non-boolean overrides |
| `test_ledger.py:78–84` | Rejected active review after reload or failed-operation rollback |
| `test_ledger.py:104–114` | Unverified approval between reopen and rejection |
| `test_ledger.py:116–132` | Stale and escalated resolution, invalid item containers |
| `test_ledger.py:134–141` | Amend chaining after reload and repeated source amendment |
| `test_ledger.py:161–175` | Failed batch mutating existing nested records |
| `test_ledger.py:177–182` | Historical approval resurrection and underscore-prefixed IDs |

### Recommended repair order

1. Make both gates evaluate the authoritative active record. Reject ambiguous commit references.
2. Normalize and validate inputs before policy evaluation.
3. Enforce active-request and escalation checks in the shared resolution helper.
4. Replace shallow transaction snapshots with independent state copies.
5. Persist amend eligibility metadata and preserve user-controlled dictionary keys.
6. Preserve reopen restrictions through unverified approvals.
7. Add regression tests covering each counterexample, including reload and rollback variants.

**Review method:** Read-only static inspection of all six requested Python files and `SPEC.md`. Counterexamples are derived from the implementation's control flow and have not been executed. No files were edited. Section 7 non-goals are excluded from the findings.

**Verdict: NEEDS_REVISION**
