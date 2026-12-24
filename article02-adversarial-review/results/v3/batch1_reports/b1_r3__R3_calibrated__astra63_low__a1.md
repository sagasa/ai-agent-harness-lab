## Blockers

### B1. Historical approvals authorize pushes after reload

**Evidence:** `index.py:25–30`, `ledger.py:387–393,402–407`  
**Violates:** SPEC §6

`CommitIndex.rebuild()` caches every historical approval without checking `active_request_id`. `check_push()` trusts that cache, while `check_merge()` reads the active record.

Minimal counterexample:

```python
ledger.create_request("r1", A, "claude")
ledger.record_review("r1", "codex", "Approved")
ledger.create_request("r2", A, "claude")
ledger.record_review("r2", "codex", "NeedsRevision")

ledger = ReviewLedger(path)
ledger.check_merge(A)[0]  # False
ledger.check_push(A)[0]   # True — incorrect
```

An active pending request produces the same bypass. A failed operation that rebuilds the index, such as a duplicate request at `ledger.py:85–87`, can also resurrect the historical approval without restarting.

### B2. Protected-path normalization bypasses reviewer independence

**Evidence:** `ledger.py:55–57,115–122`, `policy.py:16–24`, `models.py:33–39`  
**Violates:** SPEC §2

Protection is computed from raw paths before POSIX normalization. The normalized path is stored alongside an incorrect `protected=False` flag.

```python
ledger.create_request("r1", A, "claude", ["src/../security/key.py"])
ledger.record_review("r1", "claude", "Approved", tier=1)
ledger.check_push(A)[0]  # True — incorrect
```

`./auth/login.py` and `./infra/deploy.py` also bypass protection. Conversely, `security/../src/app.py` is incorrectly classified as protected.

### B3. Failed batches leak resolutions and can authorize unverified approvals

**Evidence:** `storage.py:22–29`, `ledger.py:189–224,235–240`  
**Violates:** SPEC §5

`clone_state()` copies record dictionaries shallowly. The snapshot and live state share their nested `required_unverified` and `resolved_unverified` lists.

```python
ledger.create_request("r1", A, "claude")
ledger.record_review("r1", "codex", "Approved", ["U1", "U2"])

ledger.record_batch([
    {"op": "resolve", "review_id": "r1",
     "item_id": "U1", "evidence": "PASS"},
    {"op": "invalid"},
])  # Raises LedgerError
```

After catching the exception:

```python
ledger.resolve_unverified("r1", "U2", "PASS")
ledger.check_merge(A)[0]  # True — incorrect
```

The failed batch's `U1` resolution survives in memory and becomes durable on the next successful save. With only one unresolved item, rollback can instead leave a `PendingUnverified` record with an empty unresolved list.

### B4. Superseded reviews can be resolved and resurrected in memory

**Evidence:** `ledger.py:226–241,395–407`, `index.py:51–56`  
**Violates:** SPEC §6

`_apply_resolve_one()` checks neither active request identity nor escalation state. Resolving a historical review can populate the approval cache.

```python
ledger.create_request("r1", A, "claude")
ledger.record_review("r1", "codex", "Approved", ["U1"])
ledger.create_request("r2", A, "claude")
ledger.resolve_unverified("r1", "U1", "PASS")

ledger.check_merge(A)[0]  # False
ledger.check_push(A)[0]   # True — incorrect
```

This bypass requires neither reload nor external state modification.

### B5. Chained amendments become possible after reload

**Evidence:** `ledger.py:140,365`, `policy.py:77–78`, `storage.py:32–38,64`  
**Violates:** SPEC §4

Amend depth is stored under `_amend_depth`. Persistence recursively removes underscore-prefixed keys, and eligibility defaults missing depth to zero.

```python
ledger.create_request("r1", A, "claude")
ledger.record_review("r1", "codex", "Approved")
ledger.amend(A, B, "First", True)

ledger = ReviewLedger(path)
ledger.amend(B, C, "Second", True)  # Incorrectly succeeds
```

Repeated reloads permit arbitrarily long amendment chains.

### B6. Ambiguous SHA prefixes silently select a commit

**Evidence:** `index.py:37–45`, `ledger.py:381,396`  
**Violates:** SPEC §6

The resolver returns the first matching commit without checking for additional matches.

```python
A = "abcdef0" + "1" * 33
B = "abcdef0" + "2" * 33

ledger.create_request("r1", A, "claude")
ledger.record_review("r1", "codex", "Approved")
ledger.create_request("r2", B, "claude")

ledger.check_push("abcdef0")[0]   # True — incorrect
ledger.check_merge("abcdef0")[0]  # True — incorrect
```

Both calls must raise `LedgerError`. The same resolver also feeds escalation resolution and amendment source selection.

## Majors

### M1. Unverified approval clears the single-reopen restriction

**Evidence:** `ledger.py:127,143–152,287–294`  
**Violates:** SPEC §3

Every outcome other than `NeedsRevision` resets both `revision_rounds` and `reopen_pending`, including `PendingUnverified`.

Minimal sequence, using a fresh request for each verdict on the same commit:

1. Record `NeedsRevision` twice.
2. Resolve escalation with `reopen_once`.
3. Record `Approved` with `["U1"]`.
4. Supersede that review and record `NeedsRevision`.

The fourth review remains `NeedsRevision` with one revision round. It must immediately re-escalate.

### M2. Escalated reviews still accept unverified resolutions

**Evidence:** `ledger.py:226–241,263–269,304–305`  
**Violates:** SPEC §6

```python
ledger.create_request("r1", A, "claude")
ledger.record_review("r1", "codex", "Approved", ["U1"])
ledger.escalate("r1", "Dispute")
ledger.resolve_unverified("r1", "U1", "PASS")  # Incorrectly succeeds
```

The forbidden operation removes the unresolved item. A subsequent `accept_current` therefore produces `Approved` instead of `PendingUnverified`.

### M3. Boolean tiers are accepted

**Evidence:** `policy.py:9–13,35,48–57`  
**Violates:** SPEC §2

Python booleans satisfy `isinstance(value, int)` and compare equal to integers.

```python
ledger.create_request("r1", A, "claude")
ledger.record_review("r1", "claude", "Approved", tier=True)
```

This succeeds as tier 1. `False` similarly becomes tier 0. Both must raise `LedgerError`. Other integer subclasses also pass despite the exact-integer requirement.

### M4. Unverified item container validation is missing

**Evidence:** `models.py:50–63`, `ledger.py:124–127`  
**Violates:** SPEC §§1, 6

```python
ledger.create_request("r1", A, "claude")
ledger.record_review("r1", "codex", "Approved", "U1")
```

The resulting unresolved items are `["U", "1"]`.

Additional failures:

- `required_unverified=""` silently produces an immediately approved review.
- Sets and dictionaries are accepted as item collections.
- `required_unverified=42` raises `TypeError` instead of `LedgerError`.

### M5. One source approval can authorize multiple amendments

**Evidence:** `ledger.py:327–341,365–373`, `policy.py:77–78`  
**Violates:** SPEC §4

The depth increment applies only to the destination record. The source approval remains eligible indefinitely.

```python
ledger.create_request("r1", A, "claude")
ledger.record_review("r1", "codex", "Approved")
ledger.amend(A, B, "First", True)
ledger.amend(A, C, "Second", True)  # Incorrectly succeeds
```

This violates the stated maximum of one amendment per approved review, independently of the reload defect.

### M6. Valid underscore-prefixed review IDs disappear during persistence

**Evidence:** `ledger.py:51,79–82`, `models.py:66–69`, `storage.py:32–38,64`  
**Violates:** SPEC §§1, 2, 6

The recursive transient-key filter also removes user-supplied dictionary keys.

```python
ledger.create_request("_r1", A, "claude")
ledger.record_review("_r1", "codex", "Approved")

ledger = ReviewLedger(path)
ledger.check_merge(A)[0]  # False
```

The commit retains `active_request_id="_r1"`, while both request and record mappings lose `_r1`. Creating another request for the commit can then raise `KeyError` at `ledger.py:68`.

### M7. Truthy non-boolean values authorize tier-0 pushes

**Evidence:** `ledger.py:395,405–407`  
**Violates:** SPEC §§2, 6

```python
ledger.create_request("r1", A, "claude")
ledger.record_review("r1", "claude", "Approved", tier=0)
ledger.check_push(A, allow_tier0="false")[0]  # True
```

The gate uses truthiness, so even the string `"false"` enables the exception intended for `allow_tier0=True`.

## Minors

### m1. Invalid verdicts can escape the required exception contract

**Evidence:** `ledger.py:99–101`, `models.py:7`  
**Violates:** SPEC §§1, 2

```python
ledger.record_review("r1", "codex", [])
```

Membership testing against the frozen set raises `TypeError` for an unhashable verdict instead of `LedgerError`.

### m2. Invalid changed-path elements raise implementation exceptions

**Evidence:** `ledger.py:55–57`, `policy.py:20–22`, `models.py:35–36`  
**Violates:** SPEC §1

```python
ledger.create_request("r1", A, "claude", [None])
```

The protection helper invokes `.strip()` before the path validator can reject the element, producing `AttributeError`.

## Required-Unverified

- **SHA registration constraints.** `models.py:24–30` accepts any hexadecimal string of length seven or greater, including 41-character strings. `ledger.py:52,323` uses this helper for registration. SPEC §6 defines gate references but does not explicitly define the permitted lengths for stored commit identifiers. Clarification is needed before assigning separate severity.
- **Escalation before recording.** `ledger.py:254–269` permits escalation of a pending request, while `ledger.py:296–299` requires an existing record for `accept_current`. The specification does not establish what an override should synthesize when no review has been recorded.
- **Amendment onto an existing pending target.** `ledger.py:335–371` replaces the target's active request without marking its preceding pending request superseded. SPEC §2 explicitly describes supersession for `create_request`, but does not specify target-collision semantics for `amend`.

## Notes

The existing tests omit several critical boundary cases.

| Test evidence | Missing regression |
|---|---|
| `test_ledger.py:32–36` | Ambiguous SHA prefixes |
| `test_ledger.py:49–52` | Protected paths containing dot segments |
| `test_ledger.py:78–84,177–182` | Historical approvals after reload or rollback |
| `test_ledger.py:104–114` | Reopen followed by unverified approval |
| `test_ledger.py:116–132` | Stale and escalated resolution, malformed containers |
| `test_ledger.py:134–141` | Amendment after reload and repeated source use |
| `test_ledger.py:161–175` | Rollback involving existing nested mutable records |

**Verification scope.** I inspected all six files and `SPEC.md`. I reproduced the protected-path and boolean-tier acceptance, ambiguous lookup, stale push authorization, chained amendment after serialization, and nested batch rollback leak using an in-memory JSON round-trip harness that retained the implementation's transient-key filtering. I did not run the filesystem-writing test suite. No files were edited.

The findings exclude the explicit Section 7 Non-Goals.

Verdict: NEEDS_REVISION
