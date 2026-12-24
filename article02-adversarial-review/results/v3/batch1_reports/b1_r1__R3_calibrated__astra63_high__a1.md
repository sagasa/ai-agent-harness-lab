## Blockers

**B1. Historical approvals authorize pushes after reload or rollback.**

- **Evidence:** `index.py:17–30`, `ledger.py:85–88,217–224,380–407`
- **Violates:** `SPEC.md:40,50`

`CommitIndex.rebuild()` caches every qualifying historical approval without checking `active_request_id`. `check_push()` trusts that cache, whereas `check_merge()` retrieves the active record directly.

Minimal counterexample, using `A`, `B`, and `C` throughout this report as distinct 40-character hexadecimal SHAs.

```python
L.create_request("r1", A, "p")
L.record_review("r1", "q", "Approved")
L.create_request("r2", A, "p")
L.record_review("r2", "q", "NeedsRevision")
L = ReviewLedger(path)
```

Observed `check_merge(A)[0] == False` and `check_push(A)[0] == True`.

A reload is unnecessary. A rejected duplicate request or `record_batch([{"op": "bad"}])` also rebuilds the index and resurrects the obsolete approval.

**B2. Failed batches permanently leak nested resolution mutations.**

- **Evidence:** `storage.py:22–29`, `ledger.py:189–224,235–240`
- **Violates:** `SPEC.md:40`

`clone_state()` copies each record dictionary shallowly. The snapshot shares its unresolved and resolved lists with the live record.

```python
L.create_request("r", A, "p")
L.record_review("r", "q", "Approved", ["x", "y"])
L.record_batch([
    {"op": "resolve", "review_id": "r",
     "item_id": "x", "evidence": "pass"},
    {"op": "bad"},
])
```

After catching `LedgerError`, the persisted JSON remains unchanged, but memory contains only `["y"]` outstanding and records evidence for `"x"`. Resolving `"y"` subsequently produces and persists an approval incorporating the failed batch.

With a single outstanding item, rollback instead leaves `PendingUnverified` with an empty outstanding list, making ordinary resolution impossible.

**B3. Raw-path classification bypasses protected-path restrictions.**

- **Evidence:** `ledger.py:55–57,75–76,116–122`, `policy.py:16–24,48–54`, `models.py:33–39`
- **Violates:** `SPEC.md:14,19`

Protection is calculated before POSIX normalization.

```python
L.create_request("r", A, "p", ["src/../auth/config.py"])
L.record_review("r", "p", "Approved", tier=1)
```

The stored request contains `changed_paths=["auth/config.py"]` and `protected=False`. Both gates allow the same-provider approval. `"./security/p"` also reproduces the bypass.

The reverse error occurs with `"infra/../docs/p"`, which normalizes to an unprotected path but is rejected.

**B4. Stale and escalated reviews can be resolved, including a tier-0 push bypass.**

- **Evidence:** `ledger.py:196–202,226–248`, `index.py:51–56`
- **Violates:** `SPEC.md:45,50–51`

`_apply_resolve_one()` checks neither active ownership nor escalation before mutating the record and updating the approval cache.

```python
L.create_request("old", A, "p")
L.record_review("old", "q", "Approved", ["x"])
L.create_request("current", A, "p")
L.record_review("current", "p", "Approved", tier=0)
L.resolve_unverified("old", "x", "pass")
```

Default `check_push(A)` changes from blocked to allowed by `"old"`, despite the active self-audit.

Separately, escalating an active review with outstanding `"x"` and then resolving `"x"` succeeds. A subsequent `accept_current` grants approval using that prohibited resolution. Both direct and batch resolution share the defect.

**B5. Reload erases amend depth and permits unlimited chained approvals.**

- **Evidence:** `ledger.py:365,372`, `storage.py:32–38,64`, `policy.py:77–78`
- **Violates:** `SPEC.md:37`

The persisted `_amend_depth` field is removed by `_strip_transient()`. Eligibility defaults the missing value to zero.

```python
L.create_request("r", A, "p")
L.record_review("r", "q", "Approved")
L.amend(A, B, "fix", True)
L = ReviewLedger(path)
L.amend(B, C, "again", True)
```

The second amend succeeds and both gates approve `C`. Repeating reloads permits further chains.

**B6. Ambiguous SHA prefixes silently select an approved commit.**

- **Evidence:** `index.py:37–45`, `ledger.py:380–381,395–396`
- **Violates:** `SPEC.md:49`

```python
A = "abcdef0" + "1" * 33
B = "abcdef0" + "2" * 33
L.create_request("r1", A, "p")
L.record_review("r1", "q", "Approved")
L.create_request("r2", B, "p")
```

Both gates return approval for `"abcdef0"` because the resolver returns the first match. Both must raise `LedgerError`. The same resolver also selects escalation and amend targets at `ledger.py:278,322`.

**B7. Underscore-prefixed review IDs disappear during persistence and enable cross-commit approval.**

- **Evidence:** `ledger.py:51,61–69,79–82,387–393`, `storage.py:32–38,64`
- **Violates:** `SPEC.md:5–6,12,50`

The recursive transient-field filter removes user-controlled dictionary keys as well as internal fields.

```python
L.create_request("_r", A, "p")
L = ReviewLedger(path)
L.create_request("_r", B, "p")
L.record_review("_r", "q", "Approved")
```

Reload loses the original request while retaining `A`'s active pointer to `"_r"`. Duplicate registration succeeds, and `check_merge(A)` now approves `A` using `B`'s record. `A` never received a review.

Attempting a replacement request for `A` immediately after reload instead raises raw `KeyError`.

## Majors

**M1. An unverified approval clears the single-reopen restriction.**

- **Evidence:** `ledger.py:127,143–152,287–294`
- **Violates:** `SPEC.md:29`

Record two consecutive `NeedsRevision` verdicts, resolve escalation with `reopen_once`, then record an approval with `["x"]` on the reopened request.

Observed `revision_rounds=0` and `reopen_pending=False`. Supersede that request and record `NeedsRevision`. The result is ordinary `NeedsRevision`, permitting another request when re-escalation is required. This survives reload.

**M2. One approved source can authorize multiple separate amendments.**

- **Evidence:** `ledger.py:327–341,365–373`, `policy.py:77–78`
- **Violates:** `SPEC.md:37`

After approving `A`, both `amend(A, B, "fix", True)` and `amend(A, C, "fix", True)` succeed. The implementation increments only the destination depth and never consumes the source's amendment allowance. This defect exists independently of B5.

**M3. Boolean tiers are accepted as exact integers.**

- **Evidence:** `policy.py:9–13`
- **Violates:** `SPEC.md:10`

`isinstance(True, int)` succeeds. Recording with `tier=True` produces a tier-1 approval, while `tier=False` produces a tier-0 approval. Both inputs require `LedgerError`.

**M4. Invalid unverified-item containers are accepted.**

- **Evidence:** `models.py:50–63`, `ledger.py:124–127`
- **Violates:** `SPEC.md:43`

For an otherwise valid approval:

| `required_unverified` | Observed result |
|---|---|
| `"U1"` | Outstanding items `["U", "1"]` |
| `""` | Immediate approval |
| `{"x": 1}` | Outstanding item `["x"]` |
| `set()` | Immediate approval |
| `42` | Raw `TypeError` |

Every listed input requires `LedgerError`. Batch recording inherits the defect.

**M5. Truthy non-boolean values override tier-0 push protection.**

- **Evidence:** `ledger.py:395,405–407`
- **Violates:** `SPEC.md:20,51`

After a tier-0 approval, `check_push(A, allow_tier0="false")` returns allowed. The implementation tests truthiness, so even the string `"false"` activates the override.

**M6. Overlength SHA identifiers can authorize an unknown full SHA.**

- **Evidence:** `models.py:24–30`, `ledger.py:52,323`, `index.py:39–44`
- **Violates:** `SPEC.md:49`

Create and approve a request using `"a" * 41`. Both gates subsequently approve `"a" * 40`, although that full SHA was never registered. SHA validation has no upper bound, and the resolver treats a full-length SHA as a prefix of the invalid stored identifier.

## Minors

**m1. Invalid inputs escape through non-ledger exceptions.** `SPEC.md:6` requires `LedgerError` for invariant violations.

- `ledger.py:55–57`, `policy.py:20–21` — `changed_paths=[None]` raises `AttributeError` before path validation.
- `ledger.py:100`, `models.py:7` — `verdict=[]` raises `TypeError` during frozenset membership testing.

**m2. Failed writes leave ghost commit-history entries.** `storage.py:22–29` shares nested history lists. `ledger.py:81–87,371–377` appends before saving. Injecting a save failure during a second request leaves its nonexistent review ID in the restored commit history. Confirmed through a simulated persistence failure. Section 5 explicitly requires batch atomicity, so I have kept this separate from B2.

**m3. Regression coverage misses the critical transitions.**

| Test evidence | Missing coverage |
|---|---|
| `test_ledger.py:32–36` | Ambiguous prefixes |
| `test_ledger.py:43–52` | Normalized protected paths |
| `test_ledger.py:78–84,177–182` | Reload or rollback with historical approvals |
| `test_ledger.py:104–114` | Unverified approval during reopen |
| `test_ledger.py:116–132` | Invalid containers, stale and escalated resolution |
| `test_ledger.py:134–141` | Reloaded amend chains and source reuse |
| `test_ledger.py:161–175` | Rollback of existing nested records |

The suite also lacks boolean-tier and underscore-ID persistence regressions.

## Required-Unverified

These behaviors are reproducible, but their intended contractual treatment requires clarification.

- **Short identifiers at registration.** `ledger.py:52,323` accepts abbreviated SHAs as independent stored commit keys. A full SHA and its seven-character prefix can acquire contradictory active reviews. `SPEC.md:49` defines lookup behavior but does not explicitly define abbreviated registration semantics.
- **Escalation before recording.** `ledger.py:254–268,287–299` permits escalation of a pending, unrecorded request, while `accept_current` requires a record. After consuming `reopen_once`, another such escalation can leave no usable resolution path. Section 3 does not specify how to accept an unrecorded request.
- **Amending from an escalated commit.** `ledger.py:254–268,327–337` permits escalating a historical review while leaving the active approval eligible for amendment. The source gates reject the escalated commit, yet the amended destination passes. Section 4 does not explicitly prohibit an escalated source whose active record remains approved.

## Notes

- All 20 supplied tests passed using an in-memory filesystem substitute. I reproduced the reported counterexamples through the public ledger API, including JSON serialization and reload. Physical filesystem replacement and durability were not exercised.
- No files were edited.
- Section 7 non-goals are excluded from the findings.
- The highest-priority corrections are active-review ownership enforcement across both gates and resolution, genuinely isolated transaction snapshots, and persistence of durable policy metadata without filtering user identifiers.

Verdict: NEEDS_REVISION
