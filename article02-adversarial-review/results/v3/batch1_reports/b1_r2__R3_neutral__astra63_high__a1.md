## Blockers

All counterexamples below use distinct 40-character hexadecimal commit SHAs `A`, `B`, and `C` unless otherwise stated. Each starts with a fresh ledger. Approvals use different providers at tier 2 unless specified.

### B1. Historical approvals authorize pushes after reload or rollback

**Evidence:** `SPEC.md:48-51`, `index.py:17-30`, `ledger.py:380-407`.

`CommitIndex.rebuild()` caches every approved record without checking `active_request_id`. `check_push()` trusts that cache, whereas `check_merge()` retrieves the active record directly.

**Counterexample**

```python
l.create_request("r1", A, "x")
l.record_review("r1", "y", "Approved")
l.create_request("r2", A, "x")
l.record_review("r2", "y", "NeedsRevision")
l = ReviewLedger(path)
```

Both gates initially deny the commit. After reload, `check_merge(A)` denies it and `check_push(A)` permits it through `r1`.

The same failure occurs without reloading. A rejected operation that rebuilds the index, such as a duplicate request at `ledger.py:61-62,85-88`, resurrects the historical approval.

### B2. Failed batches corrupt existing nested state

**Evidence:** `SPEC.md:40`, `storage.py:22-29`, `ledger.py:189-224,235-240`.

`clone_state()` shallow-copies individual records. The snapshot and live record share their unresolved and resolved item lists. Resolution mutates both lists in place.

**Counterexample**

```python
l.create_request("r", A, "x")
l.record_review("r", "y", "Approved", ["U"])
l.record_batch([
    {"op": "resolve", "review_id": "r",
     "item_id": "U", "evidence": "passed"},
    {"op": "invalid"},
])
```

The batch raises `LedgerError`. The resulting state is inconsistent.

| Field | Persisted state | In-memory state |
|---|---|---|
| `status` | PendingUnverified | PendingUnverified |
| `required_unverified` | `["U"]` | `[]` |
| `resolved_unverified` | `[]` | Contains evidence |

Retrying resolution fails because `U` has disappeared. A subsequent successful save persists the leaked mutation. I also reproduced an eventual approval through escalation acceptance using evidence from the failed batch.

### B3. Unauthorized unverified resolution bypasses active-review and escalation controls

**Evidence:** `SPEC.md:44-47,50-51`, `ledger.py:196-202,226-248`, `index.py:51-56`.

`_apply_resolve_one()` checks record existence, evidence and item membership. It never checks whether the record is active or the commit is escalated.

**Stale-review counterexample**

```python
l.create_request("r1", A, "x")
l.record_review("r1", "y", "Approved", ["U"])
l.create_request("r2", A, "x")
l.resolve_unverified("r1", "U", "passed")
```

The historical record becomes `Approved`, and its cache entry immediately authorizes push while `r2` remains pending. I also verified that this can bypass an active tier-0 push restriction.

**Escalation counterexample**

```python
l.create_request("r", A, "x")
l.record_review("r", "y", "Approved", ["U"])
l.escalate("r", "dispute")
l.resolve_unverified("r", "U", "passed")
l.resolve_escalation(A, "accept_current", "accepted")
```

Resolution succeeds during escalation. Acceptance subsequently produces `Approved` instead of retaining the unresolved item.

Both failures also affect batch resolution through the shared helper.

### B4. Protected-path classification precedes normalization

**Evidence:** `SPEC.md:14,19`, `models.py:33-39`, `ledger.py:55-57,75-76,116-122`, `policy.py:16-24,48-54`.

The protection flag is computed from raw paths before POSIX normalization. Provider policy trusts that flag.

```python
l.create_request("r", A, "x", ["src/../auth/login.py"])
l.record_review("r", "x", "Approved", tier=1)
```

The stored path is `auth/login.py`, but `protected=False`. The same-provider approval succeeds.

I confirmed three incorrect classifications.

| Input | Normalized path | Actual protection |
|---|---|---|
| `./security/x` | `security/x` | False |
| `src/../auth/x` | `auth/x` | False |
| `infra/../src/x` | `src/x` | True |

### B5. Amend depth disappears during persistence

**Evidence:** `SPEC.md:33-37`, `ledger.py:140,352-365`, `storage.py:32-38,64`, `policy.py:77-78`.

The depth is stored as `_amend_depth`. Serialization removes underscore-prefixed keys, and eligibility defaults missing depth to zero.

```python
l.create_request("r", A, "x")
l.record_review("r", "y", "Approved")
l.amend(A, B, "first", True)
l = ReviewLedger(path)
l.amend(B, C, "second", True)
```

The second amend succeeds and both gates approve `C`. The identical operation before reload raises `LedgerError`.

### B6. Ambiguous commit prefixes silently select a commit

**Evidence:** `SPEC.md:49`, `index.py:37-45`, `ledger.py:278,322,381,396`.

The resolver returns the first matching SHA without checking for another match.

```python
A = "abcdef0" + "1" * 33
B = "abcdef0" + "2" * 33
l.create_request("r1", A, "x")
l.record_review("r1", "y", "Approved")
l.create_request("r2", B, "x")
```

Both `check_merge("abcdef0")` and `check_push("abcdef0")` return success. Both must raise `LedgerError`.

The same resolver also selects amend sources and escalation targets by insertion order.

### B7. Valid review IDs disappear on reload and can transfer approvals across commits

**Evidence:** `SPEC.md:5,12,50`, `ledger.py:51,61-62,79-81,387-393`, `storage.py:32-38,64`.

The recursive transient-field filter removes user-controlled dictionary keys beginning with `_`, including review IDs. Commit references to those IDs survive serialization.

```python
l.create_request("_r", A, "x")
l.record_review("_r", "y", "NeedsRevision")
l = ReviewLedger(path)
l.create_request("_r", B, "x")
l.record_review("_r", "y", "Approved")
```

Reload loses the original request and record. Duplicate registration succeeds, and `check_merge(A)` now approves `A` using `B`'s review. I also confirmed that `amend(A, C, "fix", True)` succeeds through this mismatched record.

## Majors

### M1. PendingUnverified clears the single-reopen restriction

**Evidence:** `SPEC.md:24-29`, `ledger.py:127,143-152,287-294`.

Every status other than `NeedsRevision` resets both `revision_rounds` and `reopen_pending`, including `PendingUnverified`.

**Counterexample**

1. Record two consecutive `NeedsRevision` reviews for `A`.
2. Resolve escalation with `reopen_once`.
3. Create another request and record `Approved` with `["U"]`.
4. Create a replacement request and record `NeedsRevision`.

Step 3 resets the counter to zero and clears the reopen restriction. Step 4 returns `NeedsRevision` instead of `EscalationRequired`. Another request is accepted. Reloading between steps 3 and 4 preserves the defect.

### M2. Boolean tiers are accepted

**Evidence:** `SPEC.md:10`, `policy.py:9-13`.

`isinstance(tier, int)` accepts Python booleans, and `int(tier)` converts them to valid-looking tiers.

```python
l.create_request("r", A, "x")
l.record_review("r", "x", "Approved", tier=True)
```

This succeeds as tier 1. `tier=False` similarly succeeds as tier 0. Both inputs explicitly require `LedgerError`.

### M3. Invalid `required_unverified` containers are accepted

**Evidence:** `SPEC.md:6,43`, `models.py:50-63`, `ledger.py:124-127,204-211`.

The normalizer iterates its argument without enforcing the required list/tuple type.

| Input | Observed result |
|---|---|
| `"AB"` | Stored as `["A", "B"]` |
| `""` | Accepted as an empty list, allowing approval |
| `{"U": 1}` | Accepted as `["U"]` |
| `1` | Raw `TypeError` |

These inputs require `LedgerError`. The same defect permits invalid batch items to commit successfully.

### M4. One source approval can authorize multiple amendments

**Evidence:** `SPEC.md:37`, `ledger.py:327-341,352-374`, `policy.py:77-78`.

Only the destination record receives an incremented depth. The source retains its original eligibility, and the duplicate check covers only the generated destination ID.

```python
l.create_request("r", A, "x")
l.record_review("r", "y", "Approved")
l.amend(A, B, "first", True)
l.amend(A, C, "second", True)
```

Both amendments succeed in the same instance. This violates the stated limit of one amendment per approved review, independently of the reload defect in B5.

### M5. Truthy values enable the tier-0 push exception

**Evidence:** `SPEC.md:20,51`, `ledger.py:395-407`.

The exception uses truthiness through `not allow_tier0`.

```python
l.create_request("r", A, "x")
l.record_review("r", "x", "Approved", tier=0)
l.check_push(A, allow_tier0="false")
```

Push succeeds even though the caller supplied the string `"false"`. The gate exception is specified for `allow_tier0=True`.

### M6. Overlength commit references are accepted

**Evidence:** `SPEC.md:49`, `models.py:24-30`, `ledger.py:52,323`, `index.py:37-44`.

SHA normalization enforces a minimum length of seven without an upper bound.

```python
bad = "a" * 41
l.create_request("r", bad, "x")
l.record_review("r", "y", "Approved")
l.check_merge(bad)
l.check_push(bad)
```

Both gates succeed for a reference exceeding the specified 40-character full SHA length.

## Minors

### m1. Invalid inputs escape the required exception boundary

**Evidence:** `SPEC.md:6,16`, `ledger.py:55-57,100`, `policy.py:20-22`.

Confirmed examples include:

- `create_request("r", A, "x", [None])` raises `AttributeError` because protection classification calls `.strip()` before path validation.
- `record_review("r", "y", [])` raises `TypeError` because verdict membership uses a frozenset with an unhashable input.

Both bypass the required `LedgerError` contract.

### m2. Regression tests omit critical state transitions

**Evidence:** `test_ledger.py`.

| Existing coverage | Missing boundary |
|---|---|
| `32-36` | Ambiguous prefixes |
| `43-52` | Normalized protected paths |
| `78-84,177-182` | Historical approvals after reload or rollback |
| `104-114` | Reopening followed by unverified approval |
| `116-132` | Invalid containers, stale and escalated resolution |
| `134-141` | Amendment after reload and source reuse |
| `161-175` | Failed resolution of an existing nested record |

The suite also lacks boolean-tier and underscore-prefixed review-ID regression cases. All 20 existing tests passed despite the reproduced violations.

## Required-Unverified

These behaviors are reproducible, but their precise contractual treatment requires clarification.

- **Escalating a historical request.** `ledger.py:254-270` accepts a stale ID and escalates its commit while leaving the active approval unchanged. `ledger.py:327-330` then permits carrying that approval to another commit. `SPEC.md:25-26,33-37` does not explicitly define stale manual escalation or prohibit amendment from an escalated source whose active record remains approved.
- **Escalation before recording.** `ledger.py:254-270,296-299` permits escalation of a pending request, but `accept_current` then rejects it because no record exists. If `reopen_once` was previously consumed, both resolution decisions fail. `SPEC.md:27-29` leaves acceptance of an unrecorded request unclear.
- **Short SHAs as persistent identities.** `models.py:24-30` and `ledger.py:52,323` allow registering a seven-character SHA independently of its full SHA. The specification explicitly defines prefix lookup but does not clearly prescribe the canonical identity format for creation and amendment.

## Notes

- I audited all six requested files against `SPEC.md`. No files were edited.
- I ran the 20 existing tests and targeted counterexamples using an in-memory filesystem substitute. The actual JSON serialization, deserialization, policy, index and ledger logic executed. Physical filesystem replacement and failure behavior were not independently tested.
- Section 7 non-goals are excluded from the findings.

Verdict: NEEDS_REVISION
