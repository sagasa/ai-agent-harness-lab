## Blockers

All counterexamples below use public ledger operations unless otherwise stated. `A`, `B`, and `C` denote distinct 40-character hexadecimal SHAs. Each review uses distinct providers unless specified.

### B1 — Reload resurrects historical approvals for push

**Spec:** §6, lines 48–51.  
**Evidence:** `index.py:17–30`, `ledger.py:25–29,380–407`.

`CommitIndex.rebuild()` caches every eligible historical approval without checking `active_request_id`. `check_push()` trusts that cache, whereas `check_merge()` reads the active record.

```python
l.create_request("r1", A, "a")
l.record_review("r1", "b", "Approved")
l.create_request("r2", A, "a")
l.record_review("r2", "b", "NeedsRevision")
l = ReviewLedger(path)
```

Observed:

- `check_merge(A)` → `False`
- `check_push(A)` → `True`, citing `r1`

A failed operation that rebuilds the index also resurrects the approval without requiring reload, including `record_batch([{}])` at `ledger.py:217–224`.

### B2 — Resolution accepts inactive and escalated reviews

**Spec:** §6, lines 44–47.  
**Evidence:** `ledger.py:195–202,226–241`, `index.py:51–56`.

`_apply_resolve_one()` checks record existence and item membership but never checks the active request or escalation state.

```python
l.create_request("r1", A, "a")
l.record_review("r1", "b", "Approved", ["U"])
l.create_request("r2", A, "a")
l.resolve_unverified("r1", "U", "passed")
```

The historical record becomes `Approved` and replaces the push cache. Merge rejects the pending active request, while push succeeds immediately.

Separately, replacing the third line with `l.escalate("r1", "dispute")` allows resolution during escalation. The item disappears, and subsequent `accept_current` grants approval.

Both paths also exist through batch resolution.

### B3 — Failed batches corrupt existing nested state

**Spec:** §5, line 40.  
**Evidence:** `storage.py:22–29`, `ledger.py:189–224,235–236`.

`clone_state()` shallow-copies records. The snapshot shares their mutable lists with the live state.

Given an existing `PendingUnverified` record `r1` requiring `["U"]`:

```python
l.record_batch([
    {"op": "resolve", "review_id": "r1",
     "item_id": "U", "evidence": "passed"},
    {"op": "invalid"},
])
```

The batch raises `LedgerError`, but the restored in-memory record contains:

| Field | Before | After failure |
|---|---|---|
| `status` | PendingUnverified | PendingUnverified |
| `required_unverified` | `["U"]` | `[]` |
| `resolved_unverified` | `[]` | Contains evidence |

The persisted JSON initially remains unchanged. Retrying resolution fails because `U` is missing, and an unrelated successful save subsequently persists the corrupted state.

### B4 — Amend depth disappears during persistence

**Spec:** §4, line 37.  
**Evidence:** `ledger.py:140,365`, `storage.py:32–38,64`, `policy.py:77–78`.

The amend limit relies on `_amend_depth`. Serialization recursively removes underscore-prefixed keys. Eligibility defaults missing depth to zero.

Given an eligible approval on `A`:

```python
l.amend(A, B, "first", True)
l = ReviewLedger(path)
l.amend(B, C, "second", True)
```

The second amend succeeds. The equivalent operation before reload correctly raises `LedgerError`.

### B5 — Protected-path policy evaluates the wrong representation

**Spec:** §2, lines 14, 19.  
**Evidence:** `ledger.py:55–57,75–76,116–122`, `models.py:33–39`, `policy.py:16–24,48–54`.

Protection is computed before POSIX normalization. The stored path and its protection flag can contradict each other.

| Input path | Stored path | Stored `protected` | Required |
|---|---|---:|---:|
| `./security/a` | `security/a` | False | True |
| `lib/../auth/b` | `auth/b` | False | True |
| `infra/../docs/f` | `docs/f` | True | False |

For the first two cases, same-provider tier-1 approval succeeds with `independent_session=True`. The third incorrectly rejects an eligible review.

### B6 — Ambiguous SHA prefixes silently select a commit

**Spec:** §6, line 49.  
**Evidence:** `index.py:37–45`, `ledger.py:381,396`.

The resolver returns the first matching SHA without checking for additional matches.

```python
A = "a" * 40
B = "aaaaaaa" + "b" * 33
l.create_request("r1", A, "a")
l.record_review("r1", "b", "Approved")
l.create_request("r2", B, "a")
```

Both gates return approval for `"aaaaaaa"`. Both must raise `LedgerError`. The result depends on insertion order.

### B7 — PendingUnverified clears the single-reopen restriction

**Spec:** §3, line 29.  
**Evidence:** `ledger.py:124–127,143–152,287–294`.

After `reopen_once`, any verdict other than `NeedsRevision` clears `reopen_pending` and resets `revision_rounds`, including an unverified approval.

Minimal sequence on one commit, using fresh review IDs:

1. Record `NeedsRevision` twice.
2. Resolve escalation with `reopen_once`.
3. Record `Approved` with `["U"]`.
4. Create another request and record `NeedsRevision`.

Observed status is `NeedsRevision`, and another request is permitted. The final rejection should re-escalate immediately.

### B8 — Serialization deletes valid review IDs and permits cross-commit record confusion

**Spec:** §§1–2 and §6, lines 5, 12, 50.  
**Evidence:** `storage.py:32–38,64`, `ledger.py:51,61–69,79–81,387–393`.

The transient-key filter also removes user-supplied dictionary keys beginning with `_`. Review IDs have no corresponding restriction.

```python
l.create_request("_r", A, "a")
l = ReviewLedger(path)
l.create_request("_r", B, "a")
l.record_review("_r", "b", "Approved")
```

The duplicate ID is accepted because the original request vanished during serialization. Commit `A` retains `_r` as its active ID, and `check_merge(A)` accepts the record belonging to `B`.

Creating a different request on `A` immediately after the first reload instead raises raw `KeyError`.

## Majors

### M1 — One source approval supports multiple amendments

**Spec:** §4, line 37.  
**Evidence:** `ledger.py:327–341,352–373`, `policy.py:77–78`.

```python
l.amend(A, B, "first", True)
l.amend(A, C, "second", True)
```

Both succeed against the same original approval. Only the destination receives incremented depth. The source never records consumption of its one permitted amendment.

### M2 — Boolean tiers are accepted

**Spec:** §2, line 10.  
**Evidence:** `policy.py:9–13`.

`isinstance(tier, int)` accepts Python booleans. Consequently:

- `tier=True` becomes tier 1.
- `tier=False` becomes tier 0.

Both successfully create records instead of raising `LedgerError`. Integer subclasses also pass the exact-integer requirement incorrectly.

### M3 — Unverified-item container validation is missing

**Spec:** §6, line 43.  
**Evidence:** `models.py:50–63`, `ledger.py:124–127,208`.

`normalize_unverified()` iterates arbitrary inputs without enforcing list or tuple membership.

| Input | Observed result |
|---|---|
| `"U1"` | `["U", "1"]` |
| `""` | `[]`, allowing immediate approval |
| `{"U": 1}` | `["U"]` |
| `12` | Raw `TypeError` |

All four inputs require `LedgerError`. Batch recording inherits the same behavior.

### M4 — Truthy non-boolean values enable tier-0 push

**Spec:** §§2 and 6, lines 20, 51.  
**Evidence:** `ledger.py:395,405–407`.

Given a tier-0 approval:

```python
l.check_push(A, allow_tier0="false")
```

Returns `True`. The condition uses truthiness, allowing a value other than the specified `True` to enable push.

### M5 — SHA validation accepts overlong commit identifiers

**Spec:** §6, line 49.  
**Evidence:** `models.py:24–30`, `ledger.py:52,323`, `index.py:39–44`.

A 41-character hexadecimal identifier can be registered, approved and passed to both gates. Its first 40 characters also resolve as a prefix of that invalid identifier.

The shared normalizer checks minimum length only.

## Minors

### m1 — Invalid inputs leak built-in exceptions

**Spec:** §1, line 6.  
**Evidence:** `ledger.py:55–57,100`, `policy.py:20–21`.

- `record_review("r", "b", [])` raises `TypeError` during frozenset membership testing.
- `create_request("r", A, "a", [None])` raises `AttributeError` before path validation.
- `changed_paths=12` raises `TypeError` during list conversion.

These violate the uniform `LedgerError` contract.

### m2 — Failed saves leave phantom commit history

**Evidence:** `storage.py:22–29`, `ledger.py:59,81–87,371–378`.

With an existing request `r1`, simulate a `LedgerError` from `store.save()` while creating `r2`. Rollback restores the active ID to `r1`, but commit history remains `["r1", "r2"]`.

This is another consequence of shallow snapshots. The explicit batch atomicity requirement is addressed separately in B3.

## Required-Unverified

These behaviors warrant clarification or additional verification before assigning stronger severity.

- **Escalating historical requests.** `ledger.py:254–270` accepts inactive IDs and changes the commit's escalation state. Section 3 does not explicitly restrict `escalate()` to active IDs.
- **Amend onto an existing pending target.** `ledger.py:335–371` replaces the active request without marking the previous pending request `Superseded`. Section 2 explicitly requires supersession for `create_request`, while Section 4 leaves amend-target collision semantics unspecified.
- **Explicit `PendingUnverified` without items.** `ledger.py:125–126` rejects this combination. Section 2 lists the verdict as valid but does not explicitly establish whether it requires outstanding items.
- **Physical filesystem failure behavior.** `storage.py:62–75` uses temporary-file replacement. Actual filesystem interruption and replacement failures were not exercised under the read-only review constraint.

## Notes

**Test coverage.** All 20 existing tests passed using an in-memory filesystem substitute that exercised the actual JSON serialization, loading, policy, index and ledger implementations. The counterexamples above were independently reproduced with that setup, including reload and rollback behavior. No files were edited.

The passing suite leaves substantial gaps:

| Existing coverage | Missing regression |
|---|---|
| `test_ledger.py:32–36` | Ambiguous prefixes |
| `test_ledger.py:43–57` | Normalized protected paths and boolean tiers |
| `test_ledger.py:78–84,177–182` | Historical approval after reload or failed-operation rollback |
| `test_ledger.py:104–114` | Unverified approval after reopen |
| `test_ledger.py:116–132` | Stale and escalated resolution, invalid containers |
| `test_ledger.py:134–141` | Amend after reload and repeated source amendment |
| `test_ledger.py:161–175` | Rollback of nested mutations to existing records |

Section 7 non-goals were excluded from severity findings.

**Verdict: NEEDS_REVISION**
