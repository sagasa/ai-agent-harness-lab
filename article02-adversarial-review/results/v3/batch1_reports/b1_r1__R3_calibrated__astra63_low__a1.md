## Blockers

### B1. Historical approvals authorize pushes after reload

**Spec §6 — Active-review-only symmetric gates.**

- `index.py:25–30` rebuilds the approval cache from every approved record without checking the commit’s active request.
- `ledger.py:395–407` trusts that cache without verifying the cached review ID.
- `ledger.py:387–393` performs the correct active-record lookup for merge.

Minimal counterexample:

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved")
l.create_request("r2", A, "alice")

l = ReviewLedger(path)
l.check_merge(A)[0]  # False
l.check_push(A)[0]   # True — historical r1
```

**Impact:** A pending or rejected replacement review can be bypassed by restarting the ledger. A failed operation that calls `index.rebuild()` can trigger the same behavior without restarting, e.g. `ledger.py:180–183`.

### B2. Resolving a stale review resurrects its approval

**Spec §6 — Non-active resolution must fail.**

- `ledger.py:226–241` never checks `active_request_id`.
- `ledger.py:237–240` promotes the historical record and updates the approval cache.
- `index.py:51–56` accepts that historical record as the commit’s approval.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved", ["U"])
l.create_request("r2", A, "alice")
l.record_review("r2", "bob", "NeedsRevision")
l.resolve_unverified("r1", "U", "passed")

l.check_merge(A)[0]  # False
l.check_push(A)[0]   # True
```

**Impact:** An explicitly rejected active review can be bypassed in memory. The batch resolution path shares this defect through `ledger.py:195–202`.

### B3. Protected-path normalization happens after the policy decision

**Spec §2 — Protected paths must be evaluated in normalized POSIX form.**

- `ledger.py:55–57` computes protection from raw paths before normalization.
- `policy.py:20–23` performs a prefix check without resolving dot segments.
- `models.py:37–39` normalizes correctly for this example, but that result never determines protection.
- `ledger.py:116–122` trusts the incorrect stored flag.

```python
l.create_request("r1", A, "alice", ["src/../auth/login.py"])
l.record_review("r1", "alice", "Approved", tier=1)
```

The request stores `changed_paths=["auth/login.py"]` alongside `protected=False`. Recording succeeds and both gates allow the approval.

`"./security/policy.py"` provides an even smaller counterexample.

### B4. Failed batches corrupt nested in-memory state

**Spec §5 — Batch rollback must include nested mutable state.**

- `storage.py:22–29` shallow-copies individual dictionaries, retaining shared nested lists.
- `ledger.py:235–236` mutates those lists in place.
- `ledger.py:217–224` restores the already-mutated snapshot.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved", ["U"])

l.record_batch([
    {"op": "resolve", "review_id": "r1",
     "item_id": "U", "evidence": "passed"},
    {},
])
```

The batch raises `LedgerError`, but the resulting state differs across the persistence boundary.

| Field | In memory | Reloaded |
|---|---|---|
| `status` | `PendingUnverified` | `PendingUnverified` |
| `required_unverified` | `[]` | `["U"]` |
| `resolved_unverified` | Contains `U` | `[]` |

**Impact:** The failed batch consumes evidence and leaves an inconsistent record. A subsequent successful save can persist the corruption.

The same shallow snapshot also exposes commit history to failed-save mutations at `ledger.py:81–87` and `ledger.py:371–377`.

### B5. Reload removes amend depth and permits chained amendments

**Spec §4 — Chained amendments must fail across reloads.**

- `ledger.py:365` stores the depth in `_amend_depth`.
- `storage.py:32–38,64` recursively removes underscore-prefixed keys during serialization.
- `policy.py:77–78` interprets missing depth as zero.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved")
l.amend(A, B, "first", True)

l = ReviewLedger(path)
l.amend(B, C, "second", True)  # Succeeds
```

**Impact:** Repeated reloads permit arbitrarily long approval inheritance chains.

### B6. Ambiguous SHA prefixes authorize the first matching commit

**Spec §6 — Ambiguous references must raise `LedgerError`.**

`index.py:37–45` returns the first prefix match without checking for another match. Both gates share this resolver at `ledger.py:381,396`.

```python
A = "abcdef0" + "1" * 33
B = "abcdef0" + "2" * 33

l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved")
l.create_request("r2", B, "alice")

l.check_merge("abcdef0")[0]  # True
l.check_push("abcdef0")[0]   # True
```

**Impact:** Both gates can authorize an ambiguous reference even when another matching commit has no approval. The result depends on registration order.

## Majors

### M1. Unverified approvals erase the single-reopen restriction

**Spec §3.**

`ledger.py:287–293` establishes the reopen restriction, but `ledger.py:143–152` clears both `revision_rounds` and `reopen_pending` for every verdict other than `NeedsRevision`.

```python
# r1 and r2 are consecutive NeedsRevision reviews on A.
l.resolve_escalation(A, "reopen_once", "final retry")

l.create_request("r3", A, "alice")
l.record_review("r3", "bob", "Approved", ["U"])
l.create_request("r4", A, "alice")
l.record_review("r4", "bob", "NeedsRevision")
```

Actual status is `NeedsRevision`. Required status is `EscalationRequired`.

The reviewer receives an additional rejection round expressly prohibited by the specification.

### M2. Resolution succeeds during escalation

**Spec §6.**

`ledger.py:226–241` never checks the commit’s `escalated` flag.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved", ["U"])
l.escalate("r1", "dispute")
l.resolve_unverified("r1", "U", "passed")  # Succeeds
```

The unresolved list becomes empty during escalation. A subsequent `accept_current` observes that empty list at `ledger.py:304–305` and grants approval.

### M3. Boolean tiers are accepted as integers

**Spec §2 — Exact integer required.**

`policy.py:9–13` uses `isinstance(tier, int)`, which accepts Python booleans, then converts them to integers.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "alice", "Approved", tier=True)
```

This succeeds as tier 1. `tier=False` succeeds as tier 0. Both must raise `LedgerError`.

### M4. Invalid unverified containers are accepted

**Spec §6 — Only lists and tuples of non-empty strings are permitted.**

`models.py:50–63` iterates arbitrary inputs without validating the container type. `ledger.py:124` passes caller input directly into this helper.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved", "U1")
```

Actual unresolved items are `["U", "1"]`.

An empty string is more consequential:

```python
l.record_review("r2", "bob", "Approved", "")
```

Given a fresh active request, this produces an immediately approved review. Dictionaries, sets and generators also evade the required container constraint.

### M5. Persistence silently deletes valid review IDs

**Spec §§1–2, 6 — Persistent review identity and duplicate rejection.**

- `ledger.py:51,79–81` accepts and stores underscore-prefixed review IDs.
- `storage.py:32–38` removes every underscore-prefixed dictionary key, including user-supplied IDs.
- `storage.py:54–60` accepts the resulting dangling references on reload.

```python
l.create_request("_r1", A, "alice")
l.record_review("_r1", "bob", "Approved")
l = ReviewLedger(path)
```

Reloaded state contains:

```python
requests == {}
records == {}
commits[A]["active_request_id"] == "_r1"
```

Both gates lose the approval. Creating another request on `A` can subsequently raise a raw `KeyError` at `ledger.py:68`.

### M6. A single source approval can authorize multiple amendments

**Spec §4 — At most one amend per approved review.**

`ledger.py:327–330,339–341,365–372` checks the source depth but only increments depth on the destination. The source remains reusable.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved")
l.amend(A, B, "first", True)
l.amend(A, C, "second", True)  # Succeeds
```

Both destinations inherit approval from the same source review. This independently violates the per-review limit without requiring reload.

## Minors

### m1. Input validation leaks native exceptions

**Spec §1 — Invariant violations must raise `LedgerError`.**

| Counterexample | Actual exception | Evidence |
|---|---|---|
| `record_review("r", "bob", [])` | `TypeError` | `ledger.py:100` |
| `record_review("r", "bob", "Approved", 42)` | `TypeError` | `models.py:56` |
| `create_request("r", A, "alice", [None])` | `AttributeError` | `ledger.py:56`, `policy.py:21` |
| `create_request("r", A, "alice", 42)` | `TypeError` | `ledger.py:55` |

The recording examples assume an otherwise valid active request.

### m2. Overlong SHA references are accepted

**Spec §6 — Full SHA or valid prefix.**

`models.py:24–30` enforces a minimum length but no maximum. `ledger.py:52` and `index.py:39–41` consequently permit an overlong identifier to become an exact-match gate reference.

```python
bad = "a" * 41
l.create_request("r1", bad, "alice")
l.record_review("r1", "bob", "Approved")
l.check_merge(bad)[0]  # True
```

A 41-character string is neither a 40-character SHA nor its prefix.

### m3. Baseline tests miss the critical boundary cases

`test_ledger.py` contains several positive or narrowly scoped tests that leave the corresponding negative invariants uncovered.

| Existing coverage | Missing regression |
|---|---|
| `32–36` | Ambiguous SHA prefix |
| `49–52` | Protected paths containing dot segments |
| `78–84` | Historical approval after reload or rollback |
| `104–114` | Unverified approval following reopen |
| `116–132` | Stale/escalated resolution and invalid containers |
| `134–141` | Reloaded amendment chain and source reuse |
| `161–175` | Nested rollback of existing records |
| `177–182` | Reload with historical approvals and underscore IDs |

## Required-Unverified

- **Strictness of `allow_tier0`.** `ledger.py:405` accepts any truthy value, so `allow_tier0="false"` authorizes a self-audit push. This behavior was reproduced. Sections 2 and 6 specify `allow_tier0=True`, but do not explicitly impose strict boolean identity as §4 does for `verified_cmd_ok`. Confirm the intended input contract before assigning severity.
- **Registration using abbreviated SHAs.** `ledger.py:52,323` uses the same normalization helper for stored identifiers and lookup references. This permits abbreviated commit keys that can shadow longer identifiers through `index.py:40–41`. Section 6 defines lookup behavior, but the required registration length needs clarification. The ambiguous-lookup violation itself is established in B6.
- **Manual escalation of historical IDs.** `ledger.py:254–270` permits escalation through an inactive request. Section 3 does not explicitly restrict `escalate()` to active IDs. Confirm whether historical escalation is intentional.
- **Physical filesystem failure behavior.** Actual replace, flush and filesystem failure paths were not exercised under the read-only constraint.

## Notes

- Reviewed all six requested files against `SPEC.md`. No files were edited.
- All 20 existing tests passed using an in-memory filesystem harness that retained the implementation’s JSON serialization and reload logic. The harness avoided writing temporary files.
- Reproduced the historical approval bypasses, protected-path bypass, nested rollback corruption, amendment defects, ambiguous lookup, reopen reset, escalation resolution, boolean tiers, string splitting and underscore-ID loss.
- Counterexamples assume independent fresh ledgers and distinct valid 40-character SHAs `A`, `B`, `C`, unless otherwise specified.
- Section 7 non-goals are excluded from the findings.

**Summary:** 6 Blockers, 6 Majors, 3 Minors. The approval gates, transactional rollback and persistence invariants are not reliable enough for approval.

Verdict: NEEDS_REVISION
