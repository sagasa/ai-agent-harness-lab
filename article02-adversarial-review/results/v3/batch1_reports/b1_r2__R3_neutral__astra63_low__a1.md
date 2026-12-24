## Blockers

### B1. Historical approvals authorize pushes after reload

**Spec:** §6, lines 48–51.

**Evidence:** `index.py:25–30`, `ledger.py:380–407`.

`CommitIndex.rebuild()` caches every eligible historical approval without checking the commit’s `active_request_id`. `check_push()` trusts this cache, whereas `check_merge()` directly evaluates the active record.

**Minimal counterexample:**

```python
A = "a" * 40
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved")
l.create_request("r2", A, "alice")

l = ReviewLedger(path)
l.check_merge(A)  # False
l.check_push(A)   # True, authorized by r1
```

The active request is pending. Both gates must reject it.

The same defect can occur without restarting. Failed operations rebuild the index during rollback at `ledger.py:85–88,180–183,217–224,249–252`, restoring historical approvals.

### B2. Superseded unverified reviews can authorize pushes

**Spec:** §6, lines 44–51.

**Evidence:** `ledger.py:226–241`, `index.py:51–56`, `ledger.py:402–407`.

`_apply_resolve_one()` never checks whether the supplied review is active. Resolving its final item promotes the historical record to `Approved` and inserts it into the push cache.

**Minimal counterexample:**

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved", ["U1"])
l.create_request("r2", A, "alice")
l.resolve_unverified("r1", "U1", "verified")

l.check_merge(A)  # False
l.check_push(A)   # True
```

Resolution must raise `LedgerError`. Instead, it bypasses the active-review requirement immediately and after reload.

### B3. Protected-path normalization occurs after policy classification

**Spec:** §2, lines 14 and 19.

**Evidence:** `ledger.py:55–57,75–76,116–122`, `policy.py:16–24,48–54`, `models.py:33–39`.

Protection is calculated from raw paths before POSIX normalization. The subsequently normalized paths are stored alongside an incorrect protection flag.

**Minimal counterexample:**

```python
l.create_request("r1", A, "alice", ["src/../security/key.py"])
l.record_review("r1", "alice", "Approved", tier=1)

l.check_merge(A)  # True
l.check_push(A)   # True
```

The stored path is `security/key.py`, but `protected` is `False`. The same bypass applies to `./auth/login.py` and `./infra/deploy.py`.

The reverse error also occurs. `security/../src/app.py` incorrectly blocks an otherwise permissible same-provider review.

### B4. Failed batches corrupt existing nested state

**Spec:** §5, line 40.

**Evidence:** `storage.py:22–29`, `ledger.py:189–224,235–239`.

`clone_state()` makes shallow copies of records and commits. Existing nested lists remain shared between the transaction and its rollback snapshot.

**Minimal counterexample:**

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved", ["U1"])

l.record_batch([
    {"op": "resolve", "review_id": "r1",
     "item_id": "U1", "evidence": "verified"},
    {"op": "invalid"},
])
```

After catching `LedgerError`, the resulting state is:

| Field | In memory | Persisted |
|---|---|---|
| `status` | `PendingUnverified` | `PendingUnverified` |
| `required_unverified` | `[]` | `["U1"]` |
| `resolved_unverified` | Contains U1 evidence | `[]` |

The failed transaction consumes the unresolved item in memory. Retrying its resolution fails, and a subsequent successful save can persist the corruption.

### B5. Reload removes amend-depth enforcement

**Spec:** §4, line 37.

**Evidence:** `ledger.py:140,365`, `storage.py:32–38,64`, `policy.py:77–78`.

Amend depth is stored as `_amend_depth`. Persistence recursively removes underscore-prefixed keys. Eligibility checking interprets missing depth as zero.

**Minimal counterexample:**

```python
B, C = "b" * 40, "c" * 40

l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved")
l.amend(A, B, "first", True)

l = ReviewLedger(path)
l.amend(B, C, "second", True)  # Succeeds
```

The second amend must raise `LedgerError`. Repeated reloads permit arbitrarily long chains.

### B6. Ambiguous SHA prefixes silently select a commit

**Spec:** §6, line 49.

**Evidence:** `index.py:37–45`, `ledger.py:380–381,395–396`.

The resolver returns the first matching SHA without checking for additional matches.

**Minimal counterexample:**

```python
X = "abcdef0" + "1" * 33
Y = "abcdef0" + "2" * 33

l.create_request("r1", X, "alice")
l.record_review("r1", "bob", "Approved")
l.create_request("r2", Y, "alice")

l.check_merge("abcdef0")  # True
l.check_push("abcdef0")   # True
```

Both operations must raise `LedgerError`. The outcome currently depends on insertion order.

The same resolver feeds escalation resolution and amend-source selection at `ledger.py:278,322`, extending the incorrect selection into state-changing operations.

### B7. PendingUnverified clears the single-reopen restriction

**Spec:** §3, line 29.

**Evidence:** `ledger.py:143–152,287–294`.

The recording logic resets `revision_rounds` and `reopen_pending` for every non-`NeedsRevision` status, including `PendingUnverified`.

**Minimal counterexample:**

```python
for rid in ["r1", "r2"]:
    l.create_request(rid, A, "alice")
    l.record_review(rid, "bob", "NeedsRevision")

l.resolve_escalation(A, "reopen_once", "final retry")

l.create_request("r3", A, "alice")
l.record_review("r3", "bob", "Approved", ["U1"])

l.create_request("r4", A, "alice")
l.record_review("r4", "bob", "NeedsRevision")
```

The final record receives `NeedsRevision` with `revision_rounds == 1`. It should trigger `EscalationRequired`. Another request is incorrectly permitted.

## Majors

### M1. Boolean tiers are accepted as exact integers

**Spec:** §2, line 10.

**Evidence:** `policy.py:9–13,35,48–57`.

Python treats `bool` as a subclass of `int`. Membership testing also equates `True` with `1` and `False` with `0`.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "alice", "Approved", tier=True)
```

This succeeds as tier 1. `tier=False` similarly succeeds as tier 0. Both must raise `LedgerError`.

The same validation also accepts other `int` subclasses despite the exact-integer requirement.

### M2. Invalid unverified containers are accepted

**Spec:** §6, line 43.

**Evidence:** `models.py:50–63`, `ledger.py:124–127,208`.

`normalize_unverified()` iterates arbitrary input without enforcing a list or tuple.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved", "U1")
```

This produces `["U", "1"]` instead of raising `LedgerError`.

Additional invalid acceptance paths include:

- `required_unverified=""` produces an immediately approved record.
- `required_unverified={"U1": False}` accepts dictionary keys.
- `required_unverified={"U1"}` accepts a set.

The same defect affects batch recording.

### M3. Escalated commits permit unverified resolution

**Spec:** §6, line 45.

**Evidence:** `ledger.py:226–241,254–270`.

Resolution checks the record and item but never inspects the commit’s escalation flag.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved", ["U1"])
l.escalate("r1", "dispute")
l.resolve_unverified("r1", "U1", "verified")  # Succeeds
```

The unresolved item is removed and evidence persisted during escalation. A subsequent `accept_current` can therefore approve a record whose required evidence was cleared through a forbidden operation.

### M4. A single source approval supports multiple sibling amends

**Spec:** §4, line 37.

**Evidence:** `ledger.py:327–341,352–374`, `policy.py:77–78`.

Only the destination receives incremented amend depth. The source approval remains eligible indefinitely.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved")
l.amend(A, B, "first", True)
l.amend(A, C, "second", True)  # Succeeds
```

Both destinations receive approvals from the same source review, violating the stated maximum of one amend per approved review. This occurs without reloading and is independent of B5.

### M5. Valid underscore-prefixed review IDs disappear during persistence

**Spec:** §1, line 5, §2, lines 11–13, and §6, line 50.

**Evidence:** `ledger.py:51,61–69,79–82`, `storage.py:32–38,64`.

The transient-key filter operates recursively on user-controlled dictionary keys, including review IDs. No review-ID restriction prohibits underscore prefixes.

```python
l.create_request("_r1", A, "alice")
l.record_review("_r1", "bob", "Approved")

l = ReviewLedger(path)
l.check_merge(A)  # False
l.check_push(A)   # False
```

The commit retains `active_request_id == "_r1"`, while the corresponding request and record disappear.

Creating another request for that commit then encounters a dangling reference at `ledger.py:68`, raising `KeyError` instead of `LedgerError`.

### M6. Invalid inputs escape the required exception boundary

**Spec:** §1, line 6, §2, line 16, and §6, line 43.

| Counterexample | Actual exception | Evidence |
|---|---|---|
| `record_review("r1", "bob", [])` | `TypeError` from unhashable verdict | `ledger.py:100` |
| `record_review("r1", "bob", "Approved", 123)` | `TypeError` from iteration | `models.py:56` |
| `create_request("r1", A, "alice", [123])` | `AttributeError` from `.strip()` | `ledger.py:55–57`, `policy.py:21` |
| `create_request("r1", A, "alice", 123)` | `TypeError` from `list()` | `ledger.py:55` |

The exception handlers generally restore state and re-raise the original exception without translating these validation failures into `LedgerError`.

### M7. Commit references longer than 40 hexadecimal characters are accepted

**Spec:** §6, line 49.

**Evidence:** `models.py:24–30`, `ledger.py:52,323`, `index.py:39–41`.

SHA normalization enforces a minimum length but no maximum.

```python
X = "a" * 41
l.create_request("r1", X, "alice")
l.record_review("r1", "bob", "Approved")
l.check_merge(X)  # True
l.check_push(X)   # True
```

A 41-character identifier is neither a full 40-character SHA nor a prefix of one.

## Minors

### m1. Test coverage misses the specified failure boundaries

**Evidence:** `test_ledger.py`.

| Existing coverage | Missing regression |
|---|---|
| Lines 32–36, unique prefix | Ambiguous prefix |
| Lines 49–52, literal protected path | Normalized protected and unprotected paths |
| Lines 59–64, integer tier 0 | Boolean tiers |
| Lines 78–84, stale approval in memory | Reload and rollback cache reconstruction |
| Lines 104–114, immediate rejection after reopen | Intervening `PendingUnverified` |
| Lines 116–132, normal resolution | Invalid containers, stale and escalated resolution |
| Lines 134–141, amend chain in memory | Reloaded amend chain and sibling amends |
| Lines 161–175, new-record rollback | Existing nested-list rollback |
| Lines 177–182, uncomplicated reload | Historical approvals and underscore-prefixed IDs |

The existing tests exercise useful baseline behavior but do not establish compliance with the stronger boundary and persistence guarantees.

## Required-Unverified

The following behaviors warrant clarification before assigning specification-violation severity.

- **Canonical SHA registration.** `ledger.py:52,323` accepts prefixes as stored commit identities. `SPEC.md:49` explicitly describes prefix lookup for gates but does not explicitly require full SHAs when creating requests or amend destinations. Separate short and full identities can represent the same intended commit.
- **Strict `allow_tier0` typing.** `ledger.py:405` accepts any truthy value, including `"false"`, as authorization to push a self-audit. `SPEC.md:20,51` says `allow_tier0=True` but does not explicitly impose the strict boolean requirement used for `verified_cmd_ok`.
- **Escalating historical reviews.** `ledger.py:254–270` permits a historical review ID to escalate its commit and changes that historical record’s status. Section 3 does not explicitly restrict manual escalation to active IDs.
- **Amending onto an existing pending commit.** `ledger.py:335–371` replaces the destination’s active request without marking its previous pending request `Superseded`. Section 2 explicitly defines supersession for `create_request`, while Section 4 leaves existing amend destinations unspecified.

## Notes

- I inspected all six requested files against `SPEC.md`.
- I independently reproduced B1, B2, and B4 using an in-memory persistence substitute that retained the implementation’s transient-key filtering. The remaining findings are based on direct code-path analysis.
- I did not run the filesystem-writing baseline suite or modify any files, consistent with the read-only instruction.
- Section 7 non-goals were excluded from severity findings.

**Verdict: NEEDS_REVISION**
