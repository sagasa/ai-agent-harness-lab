## Blockers

All counterexamples below were reproduced using the public API with an in-memory filesystem simulation exercising the actual JSON serialization and reload logic. `A`, `B`, and `C` denote distinct valid 40-character SHAs. Each example starts with a fresh ledger.

### B1. Historical approvals authorize pushes after reload

**Spec:** §6, lines 48–51.

**Evidence:** `index.py:25–30`, `ledger.py:380–407`.

`CommitIndex.rebuild()` caches every qualifying historical approval without checking the commit's active request. `check_push()` trusts that cache, while `check_merge()` checks the active record directly.

```python
l.create_request("r1", A, "a")
l.record_review("r1", "b", "Approved")
l.create_request("r2", A, "a")
l.record_review("r2", "b", "NeedsRevision")
l = ReviewLedger(path)
```

Observed:

- `check_merge(A)` → `False`
- `check_push(A)` → **`True`**, citing `r1`

The same corruption occurs without reload when a failed operation rebuilds the index, including a duplicate request at `ledger.py:85–88`.

### B2. Failed batches retain mutations and can produce durable approvals

**Spec:** §5, line 40.

**Evidence:** `storage.py:22–29`, `ledger.py:189–224, 235–240`.

`clone_state()` copies record dictionaries shallowly. Both snapshots share the nested unresolved and resolved item lists.

```python
l.create_request("r", A, "a")
l.record_review("r", "b", "Approved", ["U", "V"])

l.record_batch([
    {"op": "resolve", "review_id": "r",
     "item_id": "U", "evidence": "ok"},
    {"op": "invalid"},
])
```

The batch raises `LedgerError`, but memory retains `U` as resolved. Disk initially retains both unresolved items.

After catching the error:

```python
l.resolve_unverified("r", "V", "ok")
```

Both gates now pass, including after reload. Evidence from the rejected transaction has become durable.

### B3. Protected-path normalization bypasses reviewer independence

**Spec:** §2, lines 14 and 19.

**Evidence:** `ledger.py:55–57, 75–76, 116–122`, `policy.py:16–24`, `models.py:33–39`.

Protection is computed from raw paths before POSIX normalization.

```python
l.create_request("r", A, "a", ["src/../auth/key"])
l.record_review("r", "a", "Approved", tier=1)
```

The request stores `changed_paths=["auth/key"]` alongside `protected=False`. Same-provider approval succeeds.

`"./security/x"` also bypasses protection. Conversely, `"infra/../src/x"` incorrectly blocks an otherwise permitted review.

### B4. Inactive and escalated reviews accept unverified resolutions

**Spec:** §6, lines 44–47 and 50.

**Evidence:** `ledger.py:226–241`, `index.py:51–56`.

`_apply_resolve_one()` never checks the active request ID or the commit's escalation flag.

```python
l.create_request("r1", A, "a")
l.record_review("r1", "b", "Approved", ["U"])
l.create_request("r2", A, "a")
l.resolve_unverified("r1", "U", "ok")
```

The stale review becomes approved and populates the push cache. Merge rejects the pending `r2`, while push succeeds through `r1`.

A separate reproduction replaces the third call with `l.escalate("r1", "dispute")`. Resolution still succeeds and removes the outstanding item during escalation.

Both direct and batch resolution use this defective helper.

### B5. Amend limits disappear on reload and permit repeated source reuse

**Spec:** §4, lines 33–37.

**Evidence:** `ledger.py:322–330, 339–341, 363–372`, `policy.py:77–78`, `storage.py:32–38, 64`.

The depth is stored as `_amend_depth`. Persistence removes underscore-prefixed keys, and eligibility defaults missing depth to zero.

```python
l.create_request("r", A, "a")
l.record_review("r", "b", "Approved")
l.amend(A, B, "fix", True)
l = ReviewLedger(path)
l.amend(B, C, "second fix", True)
```

The chained amend succeeds, and both gates approve `C`.

There is also an independent in-memory violation. Calling `amend(A, B, ...)` followed by `amend(A, C, ...)` succeeds because the source approval is never marked as consumed. This violates the one-amend-per-approved-review limit.

### B6. Ambiguous prefixes silently select the first commit

**Spec:** §6, line 49.

**Evidence:** `index.py:37–45`, `ledger.py:381, 396`.

```python
A = "abcdef0" + "1" * 33
B = "abcdef0" + "2" * 33

l.create_request("r1", A, "a")
l.record_review("r1", "b", "Approved")
l.create_request("r2", B, "a")
```

Both gates return `True` for `"abcdef0"` instead of raising `LedgerError`. The resolver returns the first match without establishing uniqueness. Reload preserves the defect.

### B7. Persistence deletes valid review IDs and enables cross-commit approval reuse

**Spec:** §1, lines 5–6; §2, line 12; §6, line 50.

**Evidence:** `storage.py:32–38, 64`, `ledger.py:51, 61–69, 387–393`.

The transient-key filter recursively removes user-controlled dictionary keys beginning with `_`.

```python
l.create_request("_r", A, "a")
l.record_review("_r", "b", "Approved")
l = ReviewLedger(path)
```

After reload, both request and record mappings are empty, while `A` still references `_r`. Creating another request on `A` raises raw `KeyError`.

More seriously:

```python
l.create_request("_r", B, "a")
l.record_review("_r", "b", "Approved")
```

The duplicate ID is accepted. `check_merge(A)` now succeeds using **B's approval**, because the gate does not verify the record's commit identity.

## Majors

### M1. PendingUnverified clears the single-reopen restriction

**Spec:** §3, line 29.

**Evidence:** `ledger.py:143–152, 287–294`.

After two consecutive rejections and `resolve_escalation(A, "reopen_once", "retry")`:

```python
l.create_request("r3", A, "a")
l.record_review("r3", "b", "Approved", ["U"])
l.create_request("r4", A, "a")
l.record_review("r4", "b", "NeedsRevision")
```

Recording `r3` sets `revision_rounds=0` and `reopen_pending=False`. The rejection of `r4` returns `NeedsRevision` instead of `EscalationRequired`. Another request is accepted. Reload preserves the invalid reset.

### M2. Boolean tiers are accepted

**Spec:** §2, line 10.

**Evidence:** `policy.py:9–13`.

`isinstance(tier, int)` accepts Python booleans.

- `tier=True` becomes tier 1 and permits same-provider approval on ordinary paths.
- `tier=False` becomes tier 0 and produces a self-audit.

Both must raise `LedgerError`. Integer subclasses also bypass the exact-integer requirement.

### M3. Invalid unverified containers are accepted

**Spec:** §6, line 43.

**Evidence:** `models.py:50–63`, `ledger.py:124–127`.

For an active request:

```python
l.record_review("r", "b", "Approved", "U1")
```

Produces `required_unverified=["U", "1"]`.

An empty string or empty dictionary produces an immediately effective approval. Sets are also accepted. Passing an integer raises raw `TypeError`.

The helper validates elements without enforcing the required list/tuple container boundary.

### M4. Invalid input escapes the LedgerError contract

**Spec:** §1, line 6; §2, lines 14–16; §6, line 43.

| Input | Observed exception | Evidence |
|---|---|---|
| `verdict=[]` | `TypeError` | `ledger.py:100` |
| `changed_paths=[None]` | `AttributeError` | `ledger.py:55–57`, `policy.py:21` |
| `required_unverified=1` | `TypeError` | `models.py:56` |

The transaction handlers re-raise these exceptions unchanged. Callers handling the specified `LedgerError` cannot reliably handle invalid submissions.

### M5. Overlong SHA references are accepted

**Spec:** §6, line 49.

**Evidence:** `models.py:24–30`, `ledger.py:52, 323`, `index.py:39–44`.

```python
invalid = "a" * 41
l.create_request("r", invalid, "a")
l.record_review("r", "b", "Approved")
```

Both gates accept the 41-character reference. They also authorize its 40-character prefix against the invalid stored identity. The shared validator enforces minimum length only.

## Minors

### m1. Failed persistence leaves phantom commit history

**Evidence:** `storage.py:22–29`, `ledger.py:79–87, 367–378`.

With an existing request `r1`, inject an `OSError` during `os.replace` while creating `r2` on the same commit.

The operation raises `LedgerError` and restores the active pointer to `r1`. Memory retains `history=["r1", "r2"]`, while saved history contains only `r1`. A subsequent successful save can persist the phantom entry.

This is the same shallow-copy defect as B2, outside the explicitly mandated batch-atomicity boundary.

### m2. Regression coverage misses the critical boundaries

**Evidence:** `test_ledger.py`.

| Existing coverage | Missing counterexample |
|---|---|
| `32–36` | Ambiguous SHA prefix |
| `43–52` | Normalized protected-path aliases |
| `78–84, 177–182` | Historical approval after reload or rollback |
| `104–114` | PendingUnverified after reopening |
| `116–132` | Invalid containers, stale and escalated resolution |
| `134–141` | Reloaded amend chain and repeated source reuse |
| `161–175` | Failed batch mutating existing nested records |

All 20 baseline tests passed under simulated file I/O despite the reproduced violations.

## Required-Unverified

These behaviors were observed, but the specification leaves their precise required treatment unclear. They are excluded from the severity findings.

- **Strict push override typing.** `ledger.py:405` accepts `allow_tier0="false"` and authorizes a self-audit push. Sections 2 and 6 describe `allow_tier0=True` without the explicit strict-boolean language used for amend verification.
- **Escalating an inactive request.** `ledger.py:254–270` permits escalation through a historical request. The active approval can remain eligible for amendment while the commit is escalated (`ledger.py:327–330`). The spec does not explicitly define stale escalation or forbid amendments from escalated sources independently of active-record status.
- **Accepting an unrecorded escalation.** Escalating a pending request succeeds, but `accept_current` then raises `LedgerError` at `ledger.py:296–299`. Section 3 does not establish whether human acceptance must synthesize a missing review record.
- **PendingUnverified without items.** `ledger.py:125–126` rejects this combination. Section 2 lists the verdict as valid without specifying whether an outstanding item is mandatory.

## Notes

- No files were edited. Verification used Python with bytecode generation disabled and simulated filesystem operations. Actual filesystem durability was not exercised.
- Section 7 non-goals were excluded from the findings.
- The highest-priority repairs are active-review enforcement at every gate and resolution boundary, isolated transactional snapshots, and preservation of persistent policy metadata and user-controlled identifiers.

Verdict: NEEDS_REVISION
