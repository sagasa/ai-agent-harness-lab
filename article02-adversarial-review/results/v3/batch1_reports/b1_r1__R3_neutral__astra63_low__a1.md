## Blockers

### B1. Historical approvals authorize pushes after reload

**Spec §§1, 6** — Both gates must evaluate only the current active review, including after reload.

**Evidence:** `index.py:25–30` rebuilds the approval cache from every approved record without checking `active_request_id`. `ledger.py:402–407` trusts that cache, whereas `ledger.py:387–393` checks the active record directly.

**Minimal counterexample:**
```python
L.create_request("r1", A, "alice")
L.record_review("r1", "bob", "Approved")
L.create_request("r2", A, "alice")
L = ReviewLedger(path)

L.check_merge(A)  # False
L.check_push(A)   # True — authorized by r1
```

A rejected active review produces the same bypass. Additionally, rollback handlers such as `ledger.py:85–88` rebuild the same defective cache, making the bypass possible without restarting.

### B2. Resolving stale or escalated reviews bypasses state restrictions

**Spec §6** — Resolution must reject inactive reviews and escalated commits.

**Evidence:** `ledger.py:226–240` checks neither active identity nor escalation before mutating the record and updating the approval cache. `index.py:51–56` accepts that update unconditionally.

**Minimal counterexample:**
```python
L.create_request("r1", A, "alice")
L.record_review("r1", "bob", "Approved", ["U"])
L.create_request("r2", A, "alice")
L.resolve_unverified("r1", "U", "passed")

L.check_merge(A)  # False
L.check_push(A)   # True
```

A separate violation occurs if `escalate("r1", "dispute")` replaces the second request creation. Resolution still succeeds and removes the outstanding item during escalation. A subsequent `accept_current` can therefore approve the review without unresolved items.

### B3. Protected-path normalization bypasses tier-1 independence

**Spec §2** — Protection must be determined from normalized paths.

**Evidence:** `ledger.py:55–57` computes protection before normalization. `policy.py:20–23` performs a literal prefix check without resolving path segments. `models.py:33–39` subsequently normalizes the path, but its result never determines protection.

**Minimal counterexample:**
```python
L.create_request("r", A, "alice", ["src/../security/key.py"])
L.record_review("r", "alice", "Approved", tier=1)
```

The stored path is `security/key.py`, but `protected=False`. Both gates permit the approval. `./auth/login.py` also bypasses protection.

The reverse error exists for `security/../src/app.py`, which incorrectly blocks an otherwise eligible review.

### B4. Chained amendments become valid after reload

**Spec §4** — Amendment depth must survive persistence.

**Evidence:** `ledger.py:365` stores depth as `_amend_depth`. `storage.py:32–38,64` recursively discards underscore-prefixed keys. `policy.py:77–78` interprets missing depth as zero.

**Minimal counterexample:**
```python
L.create_request("r", A, "alice")
L.record_review("r", "bob", "Approved")
L.amend(A, B, "typo", True)
L = ReviewLedger(path)
L.amend(B, C, "another typo", True)  # Accepted
```

The resulting approval can be carried forward repeatedly by reloading between amendments.

### B5. Failed batches corrupt existing records in memory

**Spec §5** — Failed batches must preserve all nested state.

**Evidence:** `storage.py:22–29` shallow-copies individual dictionaries, sharing nested lists. `ledger.py:235–236` mutates those lists in place. `ledger.py:217–224` restores a snapshot that already contains the mutations.

**Minimal counterexample:**
```python
L.create_request("r", A, "alice")
L.record_review("r", "bob", "Approved", ["U"])

L.record_batch([
    {"op": "resolve", "review_id": "r",
     "item_id": "U", "evidence": "passed"},
    {},
])  # Raises LedgerError
```

After catching the exception:

| Field | In memory | Persisted |
|---|---|---|
| `status` | `PendingUnverified` | `PendingUnverified` |
| `required_unverified` | `[]` | `["U"]` |
| `resolved_unverified` | Contains `U` | `[]` |

The review is now internally inconsistent. A later successful, unrelated save persists the corruption.

### B6. Unverified approval defeats the single-reopen restriction

**Spec §3** — `PendingUnverified` must preserve the reopen restriction and revision count.

**Evidence:** `ledger.py:290–293` establishes the restriction. `ledger.py:143–152` clears it and resets the counter for every verdict other than `NeedsRevision`, including effective `PendingUnverified`.

**Minimal counterexample:**

1. Record two consecutive `NeedsRevision` reviews on A.
2. Resolve escalation with `reopen_once`.
3. Record a new `Approved` review with `["U"]`.
4. Supersede that review with another request.
5. Record `NeedsRevision`.

**Expected:** `EscalationRequired`.

**Actual:** `NeedsRevision`, with `revision_rounds=1`. Another rejection round is improperly available.

### B7. Ambiguous SHA prefixes select an arbitrary commit

**Spec §6** — Ambiguous prefixes must raise `LedgerError`.

**Evidence:** `index.py:37–45` returns the first matching commit without checking for additional matches. Both gates use this resolver at `ledger.py:381,396`.

**Minimal counterexample:**
```python
A = "abcdef0" + "1" * 33
B = "abcdef0" + "2" * 33

L.create_request("r1", A, "alice")
L.record_review("r1", "bob", "Approved")
L.create_request("r2", B, "alice")

L.check_push("abcdef0")   # True
L.check_merge("abcdef0")  # True
```

Both calls should raise `LedgerError`. The same resolver also selects amendment sources and escalation targets at `ledger.py:278,322`.

## Majors

### M1. One approval can authorize multiple direct amendments

**Spec §4** — At most one amendment per approved review.

**Evidence:** `ledger.py:327–330,339–341,365–373` checks source depth but increments only the destination record. Duplicate detection depends on the destination-specific generated review ID.

**Minimal counterexample:**
```python
# A has an eligible approval.
L.amend(A, B, "first", True)
L.amend(A, C, "second", True)  # Accepted
```

Choose B and C with different first 12 characters. Both receive approvals from the same source review, even without reloading.

### M2. Boolean tiers are accepted as integers

**Spec §2** — Tier must be an exact integer, explicitly excluding booleans.

**Evidence:** `policy.py:9–13` uses `isinstance(tier, int)` and converts the result with `int(tier)`.

```python
L.record_review("r", "alice", "Approved", tier=True)
```

For an unprotected request authored by `alice`, this succeeds as tier 1. `False` similarly becomes tier 0. Both must raise `LedgerError`.

### M3. Invalid unverified-item containers are accepted

**Spec §6** — Only lists and tuples of non-empty strings are permitted.

**Evidence:** `models.py:50–63` iterates arbitrary inputs without checking the container type. `ledger.py:124–127` consumes the result directly.

```python
L.record_review("r", "bob", "Approved", "U1")
```

This stores `["U", "1"]` instead of rejecting the input. An empty string is more consequential because it yields an immediately approved record. Dictionaries, sets, and generators are also accepted when their elements pass validation.

### M4. Persistence silently deletes legitimate review IDs

**Spec §§1, 2, 6** — Registered requests and approvals must persist, and duplicate IDs must remain invalid.

**Evidence:** `storage.py:32–38,64` removes every underscore-prefixed dictionary key, including user-supplied mapping keys. `ledger.py:51,79,154` permits and stores such review IDs.

```python
L.create_request("_r", A, "alice")
L.record_review("_r", "bob", "Approved")
L = ReviewLedger(path)
```

Both the request and record disappear, while `active_request_id` remains `_r`. Both gates lose the approval. Creating another request for A can then raise `KeyError` at `ledger.py:68`.

This is ordinary API-generated corruption, requiring no manual file modification.

### M5. Non-boolean push overrides authorize self-audits

**Spec §§2, 6** — Self-audit pushes are blocked unless `allow_tier0=True`.

**Evidence:** `ledger.py:405–406` tests truthiness instead of requiring `True`.

```python
L.create_request("r", A, "alice")
L.record_review("r", "alice", "Approved", tier=0)
L.check_push(A, allow_tier0="false")  # True
```

Even a string spelling `"false"` enables the override.

## Minors

### m1. Invalid inputs escape as built-in exceptions

**Spec §1** — Invariant violations must raise `LedgerError`.

| Counterexample | Actual exception | Evidence |
|---|---|---|
| `record_review("r", "bob", [])` | `TypeError` | `ledger.py:100` |
| `record_review("r", "bob", "Approved", 42)` | `TypeError` | `models.py:56` |
| `create_request("r", A, "alice", [None])` | `AttributeError` | `ledger.py:56`, `policy.py:21` |

The path failure occurs before the explicit validation in `models.py:35–36` can execute.

### m2. Overlength commit references are accepted

**Spec §6** — References represent full 40-character SHAs or prefixes thereof.

**Evidence:** `models.py:24–30` enforces a minimum length but no maximum. Registration and gate resolution both use this helper.

```python
A = "a" * 41
L.create_request("r", A, "alice")
L.record_review("r", "bob", "Approved")
L.check_merge(A)  # True
```

A 41-character value is neither a full 40-character SHA nor its prefix.

## Required-Unverified

The following behaviors are observable, but their required treatment is insufficiently specified to classify as definite violations.

- **Canonical commit registration.** `ledger.py:52,323` accepts abbreviated identifiers as stored commit identities. Section 6 explicitly permits prefixes for lookup, but does not expressly require full SHA registration. Clarify whether abbreviated registration is valid.
- **Escalating historical reviews.** `ledger.py:257–268` allows a stale review ID to escalate its commit while changing the historical record. Section 3 does not explicitly impose an active-ID requirement on `escalate`.
- **Explicit `PendingUnverified` without items.** `ledger.py:125–126` rejects this combination. Section 2 lists the verdict as valid without expressly specifying a minimum item count for that verdict.
- **Amending onto an existing pending request.** `ledger.py:335–371` replaces the active identity without marking the previous pending request `Superseded`. Section 2 explicitly defines supersession for `create_request`, while Section 4 does not define this target-collision behavior.

## Notes

**Test coverage:** The baseline suite misses the principal failure boundaries.

| Existing coverage | Missing regression |
|---|---|
| `test_ledger.py:32–36` | Ambiguous SHA prefixes |
| `test_ledger.py:49–52` | Normalized protected paths |
| `test_ledger.py:78–84` | Historical approval after reload or rollback |
| `test_ledger.py:104–114` | Unverified intermediate review after reopening |
| `test_ledger.py:116–132` | Stale/escalated resolution and invalid containers |
| `test_ledger.py:134–141` | Reloaded amendment chains and repeated source use |
| `test_ledger.py:161–175` | Failed resolution of existing nested records |
| `test_ledger.py:177–182` | Reload with conflicting historical and active records |

**Verification method:** I inspected all six files against `SPEC.md` and reproduced the central cache, resolution, amendment, rollback, ambiguity, and reopen failures using an in-memory JSON round-trip harness with the implementation’s own serialization filter. I did not run the filesystem-backed test suite or modify any files.

Section 7 non-goals are excluded from the findings.

**Verdict: NEEDS_REVISION**
