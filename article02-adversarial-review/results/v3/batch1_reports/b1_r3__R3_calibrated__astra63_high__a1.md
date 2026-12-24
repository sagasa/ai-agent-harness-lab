## Blockers

**B1. Historical approvals authorize pushes after reload or rollback.**  
`index.py:25–30`, `ledger.py:25–29,85–88,395–407` · SPEC §6, line 50

`CommitIndex.rebuild()` caches every qualifying approval without checking the commit's active request. `check_push()` trusts that cache, while `check_merge()` reads the active record.

Minimal counterexample:

```python
l.create_request("r1", A, "x")
l.record_review("r1", "y", "Approved")
l.create_request("r2", A, "x")
l.record_review("r2", "y", "NeedsRevision")
l = ReviewLedger(path)
```

Observed `check_merge(A)[0] == False` and `check_push(A)[0] == True`. A failed duplicate `create_request("r2", A, "x")` also triggers this bypass without reloading.

**B2. Resolving a superseded review can immediately authorize a push.**  
`ledger.py:196–202,226–241`, `index.py:51–56` · SPEC §6, lines 45, 50

The resolution helper never checks `active_request_id`. It promotes historical records and updates the current commit's approval cache.

```python
l.create_request("r1", A, "x")
l.record_review("r1", "y", "Approved", ["U"])
l.create_request("r2", A, "x")
l.record_review("r2", "y", "NeedsRevision")
l.resolve_unverified("r1", "U", "passed")
```

Observed merge denied and push allowed by `r1`. The batch resolution path shares this defect.

**B3. Failed batches corrupt nested state and can subsequently authorize incomplete reviews.**  
`storage.py:22–29`, `ledger.py:189–224,235–240` · SPEC §5, line 40

`clone_state()` copies record dictionaries shallowly. Both unverified lists remain shared between working state and rollback snapshot.

Start with `r1` awaiting `["U1", "U2"]`, then execute:

```python
l.record_batch([
    {"op": "resolve", "review_id": "r1",
     "item_id": "U1", "evidence": "passed"},
    {"op": "invalid"},
])
```

After `LedgerError`, persisted JSON remains unchanged, but memory contains only `["U2"]` and retains the evidence for `U1`. Resolving `U2` subsequently approves the review and persists the failed batch's mutation. Both gates then pass after reload.

**B4. Protected-path normalization happens after the policy decision.**  
`ledger.py:55–57,75–76,116–122`, `policy.py:16–24`, `models.py:33–39` · SPEC §2, lines 14, 19

```python
l.create_request("r", A, "x", ["src/../auth/token.py"])
l.record_review("r", "x", "Approved", tier=1)
```

Observed normalized path `auth/token.py` with `protected=False`. Same-provider approval succeeds. `./security/a` also bypasses protection. Conversely, `infra/../src/a` is incorrectly classified as protected.

**B5. Amend depth disappears during persistence.**  
`ledger.py:365–372`, `storage.py:32–38,64`, `policy.py:77–78` · SPEC §4, line 37

```python
# A has an eligible approval.
l.amend(A, B, "fix", True)
l = ReviewLedger(path)
l.amend(B, C, "another fix", True)
```

The serializer removes `_amend_depth`, and eligibility defaults missing depth to zero. The chained amend succeeds and both gates approve `C`. Repeated reloads permit further chaining.

**B6. Underscore-prefixed review IDs disappear and enable cross-commit approval.**  
`storage.py:32–38,64`, `ledger.py:51,61–62,79–82,327–330,387–393` · SPEC §§1, 2, 4, 6

The recursive transient-key filter also removes user-supplied dictionary keys.

```python
l.create_request("_r", A, "x")
l = ReviewLedger(path)
l.create_request("_r", B, "x")
l.record_review("_r", "y", "Approved")
```

The first request disappears from `requests` while `A.active_request_id` remains `_r`. Duplicate registration succeeds. `check_merge(A)` then authorizes `A` using `B`'s review. I also confirmed that `amend(A, C, "fix", True)` carries this unrelated approval forward.

**B7. Ambiguous SHA prefixes select the first matching commit.**  
`index.py:37–45`, `ledger.py:380–381,395–396` · SPEC §6, line 49

Register an approved commit `"a"*40` followed by a pending commit `"a"*7 + "b"*33`. Both gates accept `"aaaaaaa"` and authorize the first commit. Both must raise `LedgerError`. The same resolver also selects commits for amendment and escalation resolution.

## Majors

**M1. PendingUnverified clears the single-reopen restriction.**  
`ledger.py:143–152,287–294` · SPEC §3, line 29

Record two consecutive `NeedsRevision` verdicts, resolve with `reopen_once`, then record `Approved` with `["U"]` on a new request.

Observed `revision_rounds=0` and `reopen_pending=False`. Superseding that review and recording `NeedsRevision` produces an ordinary rejection, permitting another request. The violation survives reload.

**M2. Escalated reviews accept unverified resolutions.**  
`ledger.py:226–241,263–269,300–307` · SPEC §6, line 45

Record an approval awaiting `U`, escalate it, then call `resolve_unverified("r", "U", "passed")`. The call succeeds and removes the outstanding item. Subsequent `accept_current` issues an immediately usable approval. Resolution must reject the escalated commit.

**M3. A single approval can be amended onto multiple targets.**  
`ledger.py:327–341,352–373`, `policy.py:77–78` · SPEC §4, line 37

Given approved `A`, both `amend(A, B, "fix", True)` and `amend(A, C, "fix", True)` succeed. Only destination records receive increased depth. The source approval remains reusable, violating the one-amend-per-approved-review limit.

**M4. Boolean tiers are accepted.**  
`policy.py:9–13,48–57` · SPEC §2, line 10

`isinstance(True, int)` succeeds. `tier=True` becomes tier 1 and `tier=False` becomes tier 0. Both must raise `LedgerError`. Integer subclasses also pass the exact-type requirement incorrectly.

**M5. Invalid `required_unverified` containers are accepted.**  
`models.py:50–63`, `ledger.py:124–127` · SPEC §6, line 43

| Input | Observed result |
|---|---|
| `"U1"` | Two items, `["U", "1"]` |
| `""` | Immediate approval |
| `{"U": 0}` | Accepted as `["U"]` |
| `{"U"}` | Accepted as `["U"]` |

All four inputs must raise `LedgerError`.

**M6. Truthy non-boolean values enable tier-0 pushes.**  
`ledger.py:405–407` · SPEC §2, line 20 and §6, line 51

For a tier-0 approval, `check_push(A, allow_tier0="false")` returns success. The implementation tests truthiness even though the specified exception requires `allow_tier0=True`.

## Minors

**m1. Invalid inputs leak native exceptions.**  
`ledger.py:55–56,100`, `policy.py:20–21`, `models.py:56` · SPEC §1, line 6

Confirmed `changed_paths=[None]` raises `AttributeError`, `verdict=[]` raises `TypeError`, and `required_unverified=4` raises `TypeError`. These validation failures must surface as `LedgerError`.

**m2. Overlength SHA references are accepted.**  
`models.py:24–30`, `index.py:39–41` · SPEC §6, line 49

Registering and approving `"a"*41` succeeds. Both gates accept the 41-character reference, which cannot be a full 40-character SHA or its prefix.

**m3. Failed individual saves leave partial mutations in memory.**  
`storage.py:22–29`, `ledger.py:81–88,235–252,371–378`

With an injected `os.replace` failure, a failed request creation leaves its ID in commit history. A failed resolution leaves its nested lists mutated. The serialized state remains unchanged. This is the same shallow-copy defect as B3, although §5's explicit atomicity guarantee applies to batches.

## Required-Unverified

- **Escalation of an unrecorded request can strand a commit.** `ledger.py:254–269,287–299`. After consuming `reopen_once`, manually escalating a new pending request leaves neither resolution available. `accept_current` requires a record and another reopen is forbidden. The behavior is reproducible, but §3 does not define how an unrecorded escalation should be resolved.
- **Escalated source amendment.** `ledger.py:257–268,327–330`. Escalating a historical request leaves an active approved record eligible for amendment even while both source gates deny access. §4 does not explicitly prohibit amendment from an escalated commit whose active record remains approved.
- **Short SHA registration.** `models.py:24–30`, `ledger.py:52,323`. Creation and amendment accept abbreviated identifiers as independent commit keys. §6 defines prefix lookup semantics, but the permitted identifier lengths for write operations need clarification.
- **Actual filesystem failure behavior.** I exercised serialization, reload and injected replacement failures using in-memory filesystem substitutes to honor the no-edit requirement. Physical filesystem durability was not independently verified.

## Notes

All 20 existing tests passed using the in-memory filesystem substitute. The suite misses several decisive boundary cases.

| Existing coverage | Missing regression |
|---|---|
| `test_ledger.py:32–36` | Ambiguous prefixes |
| `test_ledger.py:49–52` | Normalized protected paths |
| `test_ledger.py:78–84,177–182` | Historical approvals after rebuild or reload |
| `test_ledger.py:104–114` | PendingUnverified during reopen |
| `test_ledger.py:116–132` | Stale and escalated resolution, invalid containers |
| `test_ledger.py:134–141` | Reloaded amend chains and repeated source amendments |
| `test_ledger.py:161–175` | Rollback of existing nested records |

No repository files were edited. Section 7 non-goals were excluded from severity findings.

Verdict: NEEDS_REVISION
