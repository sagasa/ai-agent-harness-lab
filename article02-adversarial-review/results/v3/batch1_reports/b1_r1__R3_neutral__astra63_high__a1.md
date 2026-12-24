## Blockers

**B1. Historical approvals authorize pushes after reload or rollback.**  
`SPEC.md:50` · `index.py:25–30` · `ledger.py:217–224,380–407`

`CommitIndex.rebuild()` caches every qualifying approval without checking `active_request_id`. `check_push()` trusts that cache, while `check_merge()` retrieves the active record directly.

Minimal counterexample, with `A` a valid 40-character SHA:

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved")
l.create_request("r2", A, "alice")
l.record_review("r2", "bob", "NeedsRevision")
l = ReviewLedger(path)
```

Observed `check_merge(A)` returns `False`, but `check_push(A)` returns `True` using `r1`.

A failed `record_batch([{}])` also triggers the defective rebuild without requiring a reload. A rejected operation can therefore change push authorization.

**B2. Protected-path classification permits prohibited same-provider approvals.**  
`SPEC.md:14,19` · `ledger.py:55–57,115–122` · `policy.py:16–24,48–54` · `models.py:33–39`

Protection is calculated from raw paths before POSIX normalization. The normalized paths and persisted `protected` flag can contradict each other.

```python
l.create_request("r", A, "alice", ["src/../auth/login.py"])
l.record_review("r", "alice", "Approved", tier=1)
```

Observed `changed_paths=["auth/login.py"]`, `protected=False`, and an accepted approval. Both gates pass.

`./security/x` and `/./infra/x` reproduce the bypass. Conversely, `auth/../docs/x` is incorrectly classified as protected.

**B3. Failed batches corrupt existing nested review state.**  
`SPEC.md:40` · `storage.py:22–29` · `ledger.py:189–224,235–240`

`clone_state()` copies record dictionaries shallowly. The rollback snapshot shares `required_unverified` and `resolved_unverified` lists with the live record.

```python
l.create_request("r", A, "alice")
l.record_review("r", "bob", "Approved", ["U"])
l.record_batch([
    {"op": "resolve", "review_id": "r",
     "item_id": "U", "evidence": "passed"},
    {},
])
```

The batch raises `LedgerError`, but the resulting in-memory record contains:

```python
status = "PendingUnverified"
required_unverified = []
resolved_unverified = [{"item_id": "U", "evidence": "passed"}]
```

Disk initially remains unchanged. Retrying resolution fails because `U` has disappeared. A subsequent successful write persists the corrupted state.

**B4. Reload removes the chained-amend safeguard.**  
`SPEC.md:37` · `ledger.py:365` · `storage.py:32–38,64` · `policy.py:77–78`

Amend depth is stored as `_amend_depth`. Persistence recursively removes underscore-prefixed keys, and eligibility defaults missing depth to zero.

```python
# A has an ordinary cross-provider approval.
l.amend(A, B, "first", True)
l = ReviewLedger(path)
l.amend(B, C, "second", True)
```

The second amend succeeds and both gates approve `C`. The same operation correctly fails before reload.

**B5. Ambiguous commit prefixes authorize the first matching commit.**  
`SPEC.md:49` · `index.py:37–45` · `ledger.py:381,396`

Prefix resolution returns immediately on the first match.

```python
A = "abcdef0" + "1" * 33
B = "abcdef0" + "2" * 33

l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved")
l.create_request("r2", B, "alice")
```

Both gates return `True` for `"abcdef0"` instead of raising `LedgerError`. The result depends on registration order. The same resolver is used by `amend()` and `resolve_escalation()`.

**B6. Resolving a historical review can replace the active push authorization.**  
`SPEC.md:45,50–51` · `ledger.py:226–241` · `index.py:51–56`

`_apply_resolve_one()` never verifies that the supplied review is active. It subsequently updates the approval cache using that historical record.

```python
l.create_request("r1", A, "alice")
l.record_review("r1", "bob", "Approved", ["U"])
l.create_request("r2", A, "alice")
l.record_review("r2", "alice", "Approved", tier=0)
l.resolve_unverified("r1", "U", "passed")
```

Before resolution, default push is blocked. Afterwards, `check_push(A)` succeeds using `r1`, bypassing the active tier-0 restriction. A merely pending `r2` also reproduces the unauthorized push.

**B7. PendingUnverified resets the single-reopen restriction.**  
`SPEC.md:29` · `ledger.py:143–152,287–294`

The non-rejection branch resets both `revision_rounds` and `reopen_pending`, including when approval remains unverified.

Minimal sequence on one commit:

1. Record two consecutive `NeedsRevision` verdicts.
2. Resolve escalation with `reopen_once`.
3. Record a new `Approved` review with `["U"]`.
4. Supersede it with another request and record `NeedsRevision`.

Observed step 3 sets `revision_rounds=0` and `reopen_pending=False`. Step 4 returns `NeedsRevision`, allowing another request when re-escalation is required. Reload preserves the incorrect reset.

**B8. Valid underscore-prefixed review IDs disappear from persisted state.**  
`SPEC.md:5–6,12,50` · `models.py:66–69` · `storage.py:32–38,64` · `ledger.py:61–69,387–393`

The transient-key filter also removes user-supplied dictionary keys.

```python
l.create_request("_r", A, "alice")
l.record_review("_r", "bob", "Approved")
l = ReviewLedger(path)
```

The commit still references `_r`, but both corresponding request and record are missing. Creating another request for `A` raises raw `KeyError`.

More seriously, reusing `_r` for commit `B` and approving it makes `check_merge(A)` succeed using **B's review**. This reproduces cross-commit authorization through ordinary public API calls.

## Majors

**M1. Boolean tiers are accepted.**  
`SPEC.md:10` · `policy.py:9–13`

`isinstance(tier, int)` accepts Python booleans.

- `tier=True` becomes tier 1.
- `tier=False` becomes tier 0.

Both produce recorded reviews instead of `LedgerError`. Integer subclasses are also accepted despite the exact-integer requirement.

**M2. `required_unverified` accepts invalid container types.**  
`SPEC.md:43` · `models.py:50–63` · `ledger.py:124–127`

The normalizer iterates any iterable without checking its container type.

| Input | Observed result |
|---|---|
| `"U1"` | Becomes `["U", "1"]` |
| `""` | Becomes `[]`, permitting approval |
| `{}` | Becomes `[]`, permitting approval |
| `{"U"}` | Accepted |
| `42` | Raw `TypeError` |

All violate the specified input contract.

**M3. Unverified items can be resolved during escalation.**  
`SPEC.md:45` · `ledger.py:226–241,254–270`

```python
l.create_request("r", A, "alice")
l.record_review("r", "bob", "Approved", ["U"])
l.escalate("r", "dispute")
l.resolve_unverified("r", "U", "passed")
```

Resolution succeeds while the commit is escalated. A subsequent `accept_current` immediately approves the review because the prohibited resolution removed its outstanding item. Batch resolution shares this defect.

**M4. One source approval can authorize multiple amendments.**  
`SPEC.md:37` · `ledger.py:327–341,352–373` · `policy.py:77–78`

```python
# A has an ordinary approval.
l.amend(A, B, "first", True)
l.amend(A, C, "second", True)
```

Both succeed. Only the destination receives an incremented depth. The original approval remains reusable indefinitely for distinct destinations, violating the one-amend-per-approved-review limit independently of B4.

**M5. Truthy non-boolean values bypass the tier-0 push restriction.**  
`SPEC.md:20,51` · `ledger.py:395–407`

After a tier-0 approval:

```python
l.check_push(A, allow_tier0="False")
```

Observed `True`. The condition tests truthiness, allowing a string to authorize a self-audit push without `allow_tier0=True`.

**M6. Failed persistence can leave nonexistent requests in commit history.**  
`SPEC.md:5` · `storage.py:22–29` · `ledger.py:59–87,333–378`

Starting with an existing request `r1`, simulate an `os.replace()` failure during creation of `r2`.

The operation raises `LedgerError`, but the restored commit history contains `["r1", "r2"]` while `requests` contains only `r1`. A later successful save persists the dangling history entry. Amendments to existing destination commits share the same shallow-copy problem.

## Minors

**m1. Invalid inputs leak built-in exceptions.**  
`SPEC.md:6,16` · `ledger.py:55–57,99–101` · `policy.py:20–22`

- `record_review("r", "bob", [])` raises `TypeError` from frozenset membership.
- `create_request("r", A, "alice", [None])` raises `AttributeError` before the path validator runs.

Both bypass the required `LedgerError` boundary.

**m2. SHA validation accepts overlong references.**  
`SPEC.md:49` · `models.py:24–30` · `index.py:39–44`

`normalize_sha()` enforces a minimum length without a maximum. Registering and approving `"a" * 41` succeeds. Both gates subsequently accept that 41-character reference, which cannot be a full 40-character SHA or its prefix.

## Required-Unverified

These behaviors are reproducible, but the specification does not fully define their intended handling.

- **Escalation before a verdict.** `ledger.py:254–270,287–299` allows escalation of an unrecorded request, while `accept_current` requires an existing record. After consuming `reopen_once`, escalating another unrecorded request leaves both resolution decisions unavailable and further review creation blocked. `SPEC.md:25–29` needs to define whether pre-verdict escalation is permitted and how it is resolved.
- **Escalating historical requests.** `ledger.py:254–270,327–330` allows escalation through a historical ID while the active approval remains `Approved`. That approval can still be amended onto another commit. `SPEC.md:25,33–37` does not expressly prohibit historical escalation or amendment from an escalated source.
- **Amendment onto an existing pending destination.** `ledger.py:335–371` replaces the destination's active ID while leaving its previous request marked `Pending`. `SPEC.md:13` explicitly specifies supersession for `create_request`, without defining the corresponding amend behavior.
- **Abbreviated SHAs as stored identities.** `models.py:24–30` and `ledger.py:52,323` permit seven-character commit identities during creation and amendment. `SPEC.md:49` defines prefix lookup but leaves canonical storage requirements implicit.

## Notes

All 20 baseline tests passed using the actual ledger implementation and JSON serialization with filesystem operations simulated in memory. The counterexamples above were exercised separately. No files were edited. Actual filesystem durability was not exercised.

The existing suite misses the principal failure boundaries:

| Test coverage | Missing regression |
|---|---|
| `test_ledger.py:32–36` | Ambiguous prefixes |
| `test_ledger.py:43–57` | Normalized protected paths and boolean tiers |
| `test_ledger.py:78–84,177–182` | Historical approvals after reload or rollback |
| `test_ledger.py:104–114` | Unverified approval between reopen and rejection |
| `test_ledger.py:116–132` | Invalid containers, stale resolution and escalation |
| `test_ledger.py:134–141` | Reloaded amend chains and repeated source amendments |
| `test_ledger.py:161–175` | Rollback of nested mutations to existing records |

The Section 7 non-goals are excluded from the findings.

Verdict: NEEDS_REVISION
