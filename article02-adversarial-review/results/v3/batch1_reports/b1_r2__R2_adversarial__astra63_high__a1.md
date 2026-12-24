# Review Ledger v2 — Code Review

**Verdict summary: 6 blockers, 10 majors, 8 minors.**

I read `SPEC.md`, all five implementation modules, and `test_ledger.py`. I ran all 20 existing tests successfully using an in-memory filesystem substitute and performed additional regression checks. No files were modified.

The existing suite passes despite reproducible data corruption, transaction rollback failures, inconsistent state after reload, and several explicit specification violations.

This review covers functional correctness, reliability, and specification compliance. It excludes offensive security testing and instructions for circumventing review controls.

For the reproductions below, `L` denotes a fresh `ReviewLedger`, and `A`, `B`, and `C` denote the SHA constants from `test_ledger.py`.

## Blockers

### B1. Batch rollback corrupts existing records

**Evidence:** `storage.py:22–29`, `ledger.py:189–224, 235–236`  
**Requirement:** `SPEC.md:39–40`  
**Confirmed experimentally.**

`clone_state()` shallow-copies each record using `dict(v)`. Nested lists remain shared between the live state and rollback snapshot.

`_apply_resolve_one()` mutates both shared lists in place.

**Reproduction**

```python
L.create_request("r", A, "alice")
L.record_review("r", "bob", "Approved", ["U1"])

L.record_batch([
    {
        "op": "resolve",
        "review_id": "r",
        "item_id": "U1",
        "evidence": "PASS",
    },
    {},
])
```

Catch the resulting `LedgerError` and inspect `L.state["records"]["r"]`.

| Field | Expected | Actual |
|---|---|---|
| `status` | PendingUnverified | PendingUnverified |
| `required_unverified` | `["U1"]` | `[]` |
| `resolved_unverified` | `[]` | Contains U1 |

The record is internally inconsistent. Retrying the resolution raises `LedgerError` because U1 has already disappeared.

This directly violates the explicit nested-state atomicity requirement.

### B2. Failed transactions can subsequently corrupt persisted state

**Evidence:** `storage.py:22–29, 62–71`, `ledger.py:82, 178, 215, 247`  
**Requirement:** `SPEC.md:40`  
**Confirmed experimentally.**

The corruption from B1 survives until the ledger is reloaded or another operation saves the entire state.

**Reproduction**

1. Create a record with unresolved items U1 and U2.
2. Submit a batch resolving U1 followed by an invalid operation.
3. Catch `LedgerError`.
4. Successfully create an unrelated request for B.
5. Reload the ledger.

**Actual:** U1 remains resolved in the reloaded record, despite its batch having failed.

**Expected:** The failed batch must leave no durable changes.

This makes the rollback defect a persistent data-integrity problem.

### B3. Persistence silently deletes valid review identifiers

**Evidence:** `storage.py:32–38, 64`, `ledger.py:51, 79–81`  
**Requirement:** `SPEC.md:5, 11–13`  
**Confirmed experimentally.**

`_strip_transient()` recursively removes every dictionary key beginning with `_`. This includes user-supplied identifiers in the `requests` and `records` mappings.

**Reproduction**

```python
L.create_request("_review", A, "alice")
L.record_review("_review", "bob", "Approved")
```

Reload and inspect the stored mappings.

**Actual persisted structure**

```json
{
  "requests": {},
  "records": {},
  "commits": {
    "...": {
      "active_request_id": "_review",
      "history": ["_review"]
    }
  }
}
```

A subsequent request for that commit raises `KeyError: '_review'` at `ledger.py:68`.

The API accepts the identifier, reports success, and silently loses both records.

### B4. Approval index reconstruction is inconsistent with active-review state

**Evidence:** `index.py:17–30, 47–56`, `ledger.py:380–407`  
**Requirement:** `SPEC.md:48–51`  
**Confirmed experimentally.**

`CommitIndex.rebuild()` processes historical records without consulting each commit's `active_request_id`.

Incremental index maintenance and full reconstruction consequently produce different results for identical logical ledger state.

`check_merge()` reads the active record directly. `check_push()` relies on the reconstructed cache.

**Regression reproduction**

Extend `test_ledger.py:78–84` with a reload and assert that the cached approval, merge decision, and push decision remain consistent with their pre-reload values.

The cache consistency assertion fails.

This also affects exception recovery because rollback handlers repeatedly call `index.rebuild()`.

### B5. Amend provenance is discarded during serialization

**Evidence:** `ledger.py:140, 365`, `storage.py:32–38, 64`, `policy.py:77–78`  
**Requirement:** `SPEC.md:37`  
**Confirmed by serialization inspection.**

The amend-depth field is named `_amend_depth`. The persistence layer deliberately discards underscore-prefixed keys.

A newly amended record therefore has depth 1 in memory and no depth field after serialization.

**Regression reproduction**

1. Extend `test_ledger.py:134–141` to reload the ledger after the first amend.
2. Compare the amended record's provenance before and after reload.
3. Assert that the same amend eligibility rules hold across both instances.

The provenance comparison fails. The eligibility calculation treats missing depth as zero.

The specification explicitly requires amend depth to survive reload.

### B6. Escalation can permanently deadlock a commit

**Evidence:** `ledger.py:64–65, 112–113, 254–270, 287–299`  
**Requirement:** `SPEC.md:25–29`  
**Confirmed experimentally.**

`escalate()` accepts requests that have no recorded review. `accept_current` subsequently requires a recorded review.

**Reproduction**

```python
L.create_request("r1", A, "alice")
L.escalate("r1", "Needs discussion")
L.resolve_escalation(A, "reopen_once", "Retry")

L.create_request("r2", A, "alice")
L.escalate("r2", "Still unresolved")
```

The resulting commit has no available recovery operation.

| Operation | Result |
|---|---|
| `accept_current` | No active recorded review |
| `reopen_once` | Already used |
| `record_review` | EscalationRequired |
| `create_request` | EscalationRequired |

Reloading preserves the deadlock. The public API cannot recover this commit.

## Majors

### M1. `required_unverified` accepts invalid container types

**Evidence:** `models.py:50–63`, `ledger.py:124–127`  
**Requirement:** `SPEC.md:43`  
**Confirmed experimentally.**

The implementation accepts arbitrary iterables.

| Input | Actual result | Required result |
|---|---|---|
| `"U11"` | `["U", "1"]` | `LedgerError` |
| `""` | `[]` | `LedgerError` |
| `{"U1": 0}` | `["U1"]` | `LedgerError` |
| `{"U1"}` | `["U1"]` | `LedgerError` |
| `iter(["U1"])` | `["U1"]` | `LedgerError` |

**Reproduction:** Call `normalize_unverified()` with each listed value.

The bare-string behavior is explicitly prohibited by the specification.

### M2. Exact integer tier validation is incorrect

**Evidence:** `policy.py:9–13`  
**Requirement:** `SPEC.md:10`  
**Confirmed experimentally.**

Python's `bool` is a subclass of `int`. `isinstance(tier, int)` therefore fails the exact-integer requirement.

**Regression reproduction:** Assert that `validate_tier(True)`, `validate_tier(False)`, and an `IntEnum` member raise `LedgerError`.

All three assertions fail. The function returns ordinary integers.

### M3. Protected-path classification and stored normalization disagree

**Evidence:** `ledger.py:55–57`, `policy.py:16–24`, `models.py:33–39`  
**Requirement:** `SPEC.md:14, 19`  
**Confirmed experimentally.**

Classification operates on raw paths before POSIX normalization.

**Reproduction**

```python
req = L.create_request(
    "r", A, "alice",
    changed_paths=["auth/../docs/intro"]
)
```

Actual returned fields:

```python
{
    "changed_paths": ["docs/intro"],
    "protected": True,
}
```

The normalized path is outside the protected directories. The persisted classification contradicts the persisted path.

There should be one canonical normalization procedure shared by storage and classification.

### M4. Ambiguous commit prefixes do not produce the required error

**Evidence:** `index.py:37–45`  
**Requirement:** `SPEC.md:49`  
**Confirmed experimentally.**

The resolver returns the first matching SHA without counting matches.

**Reproduction:** Register two distinct 40-character SHAs sharing the same seven-character prefix. Assert that `resolve_commit_sha()` raises `LedgerError` for that prefix.

**Actual:** The first registered commit is returned.

The result depends on insertion order, making reference resolution nondeterministic across equivalent datasets constructed in different orders.

### M5. Unverified resolution does not enforce record lifecycle

**Evidence:** `ledger.py:226–241`  
**Requirement:** `SPEC.md:44–47`  
**Confirmed experimentally.**

The resolution helper validates the record, evidence, and item identifier. It does not consult the commit's active request or escalation state.

**Regression reproduction:** Extend `test_ledger.py:116–132` with separate assertions that resolving an item on an inactive record and an escalated record raises `LedgerError` without changing either list.

Both assertions fail.

I also reproduced an unrelated active approval losing its cached entry after a historical record was updated. Merge and push then disagreed until reload.

### M6. Pending verification incorrectly resets reopen bookkeeping

**Evidence:** `ledger.py:127, 143–152, 287–294`  
**Requirement:** `SPEC.md:29`  
**Confirmed experimentally.**

The non-rejection branch unconditionally executes:

```python
cstate["revision_rounds"] = 0
cstate["reopen_pending"] = False
```

This covers `PendingUnverified`, despite the specification explicitly requiring preservation of the reopen restriction.

**Regression reproduction:** Extend `test_ledger.py:104–114` to inspect commit bookkeeping when the reopened review enters `PendingUnverified`.

| Field | Expected | Actual |
|---|---|---|
| `reopen_pending` | `True` | `False` |
| `revision_rounds` | Preserved | `0` |

### M7. Individual-operation rollback also leaks nested mutations

**Evidence:** `storage.py:22–29`, `ledger.py:81–87, 235–251, 371–377`  
**Confirmed experimentally.**

The shallow snapshot problem extends beyond batch recording.

**Reproduction**

1. Create an existing commit and request.
2. Mock `L.store.save` to raise `LedgerError`.
3. Attempt to create another request on that commit.
4. Compare memory and persisted history.

**Actual:** The failed request identifier remains in the in-memory history.

I separately reproduced the same problem during `resolve_unverified()`. A failed save removes the unresolved item and appends evidence in memory.

`amend()` uses the same history-mutation pattern.

### M8. Invalid inputs leak unrelated Python exceptions

**Evidence:** `ledger.py:55–57, 100, 124`, `policy.py:21`, `models.py:56`  
**Requirement:** `SPEC.md:6`  
**Confirmed experimentally.**

| Input | Actual exception |
|---|---|
| `changed_paths=123` | `TypeError` |
| `changed_paths=[None]` | `AttributeError` |
| `verdict=[]` | `TypeError` |
| `required_unverified=123` | `TypeError` |

**Reproduction:** Pass each value separately to its corresponding public method using otherwise valid arguments.

All should raise `LedgerError`. Callers catching the documented domain exception cannot reliably handle malformed input.

### M9. Loaded ledger structure is insufficiently validated

**Evidence:** `storage.py:47–60`, `index.py:22–30`, `storage.py:22–29`  
**Requirement:** `SPEC.md:6`  
**Confirmed experimentally.**

The loader checks only that the root and three top-level mappings are dictionaries.

**Reproduction:** Supply the loader with this malformed state through a mocked file read.

```json
{
  "requests": {},
  "records": {"r": null},
  "commits": {}
}
```

**Actual:** `AttributeError` arises at `index.py:26`.

Other unchecked conditions include:

- Missing required record fields.
- Non-dictionary commit entries.
- Dangling active request identifiers.
- Inconsistent request and record identifiers.
- Incorrect nested collection types.
- Unsupported persisted versions.

The ledger should reject structurally inconsistent state with a descriptive `LedgerError`.

### M10. Amend handling leaves inconsistent target commit state

**Evidence:** `ledger.py:335–371`  
**Confirmed experimentally.**

Amending onto an existing target replaces `active_request_id` without reconciling the previous target lifecycle.

**Reproduction**

1. Create a pending request for B.
2. Create and approve a separate request for A.
3. Amend A onto B.
4. Inspect B's original request.

The original request remains `Pending` while no longer active.

A separate reproduction involving a previously reopened target produced an approved target with `reopen_pending=True` and `revision_rounds=0`.

The specification does not fully define target replacement semantics, but these combinations are internally inconsistent and difficult to interpret reliably.

## Minors

### m1. SHA normalization accepts overlong identifiers

**Evidence:** `models.py:24–30`, `ledger.py:52, 323`  
**Requirement:** `SPEC.md:49`

**Reproduction:** Pass a 41-character hexadecimal string to `normalize_sha()`.

It is accepted. The helper enforces a minimum length but no maximum.

The same helper also permits abbreviated commit identifiers to become permanent storage keys, potentially creating separate identities for a prefix and its full SHA.

### m2. Amendment identifiers can collide with ordinary request identifiers

**Evidence:** `ledger.py:339–341`  
**Confirmed experimentally.**

Generated identifiers concatenate the source review ID with the first twelve characters of the target SHA.

**Reproduction**

1. Create and approve request `r`.
2. Register an unrelated request named `"r@amend:" + B[:12]`.
3. Attempt the first legitimate amend onto B.

The method reports that an amend already exists, even though none was recorded for B.

### m3. Save error handling begins too late

**Evidence:** `storage.py:62–75`  
**Confirmed experimentally.**

Directory creation, JSON serialization, and temporary-file creation occur before the `try` block.

**Reproduction:** Mock `tempfile.mkstemp` to raise `OSError("disk full")`.

The raw `OSError` escapes. An equivalent failure during the later write stage becomes `LedgerError`.

Persistence failures therefore have inconsistent exception behavior.

### m4. Encoding failures can leave temporary files behind

**Evidence:** `storage.py:64–75`  
**Confirmed with simulated UTF-8 writing.**

The output uses `ensure_ascii=False`, while cleanup catches only `OSError`.

**Reproduction:** Provide a path containing an unpaired surrogate, such as `"docs/\udcff.txt"`, and attempt persistence.

A UTF-8 encoding failure raises `UnicodeEncodeError`. The temporary-file cleanup handler is skipped.

This is relevant to filesystem paths decoded with Python's surrogate-escape mechanism.

### m5. Atomic replacement does not guarantee crash durability

**Evidence:** `storage.py:67–71`

The implementation flushes and synchronizes the temporary file before replacement. It does not synchronize the parent directory after `os.replace()`.

**Reproduction:** Inspect filesystem operations using mocked `os.fsync` and `os.replace` calls. Only the file descriptor is synchronized.

Atomic replacement is implemented, but persistence across a sudden system failure is not fully guaranteed on filesystems requiring directory synchronization.

This is a reliability observation. The specification does not explicitly require power-loss durability.

### m6. Escalation metadata can become stale

**Evidence:** `ledger.py:264–268, 287–307, 143–149`  
**Confirmed experimentally.**

Escalation resolution leaves `escalation_reason` in the commit. Subsequent automatic escalation does not replace it.

**Reproduction**

1. Manually escalate a recorded review with a specific reason.
2. Reopen it.
3. Record a subsequent rejection that automatically escalates.
4. Inspect `escalation_reason`.

The earlier manual reason remains associated with the new escalation.

This makes the current escalation's cause misleading.

### m7. Path normalization changes legitimate POSIX filenames

**Evidence:** `models.py:35–38`, `policy.py:21`  
**Confirmed experimentally.**

`raw.strip()` removes legitimate leading and trailing filename whitespace. Replacing every backslash with `/` also changes valid POSIX filenames containing literal backslashes.

**Reproduction**

```python
normalize_path(" notes.txt ")
```

Returns `"notes.txt"`.

The stored path can therefore differ from the actual repository filename.

### m8. Whole-ledger copying and serialization scale poorly

**Evidence:** `storage.py:22–38, 64`, `ledger.py:59, 168, 189, 244, 261, 282, 333`

Every mutation copies all top-level entries and serializes the entire ledger, including historical records and evidence.

**Reproduction:** Compare the cost of adding one request to ledgers containing 100, 1,000, and 10,000 historical records.

Each mutation requires work proportional to accumulated state. Building a ledger through repeated individual operations consequently has approximately quadratic aggregate processing cost.

This is a scalability concern within the specified JSON architecture. A database migration is unnecessary to address the immediate correctness findings.

---

## Test suite assessment

**All 20 existing tests passed** in the in-memory execution harness. The passing suite provides insufficient coverage of the specification's most consequential invariants.

| Existing coverage | Missing regression coverage |
|---|---|
| Unique prefix, `test_ledger.py:32–36` | Ambiguous prefixes and overlong SHA inputs |
| Ordinary protected path, `49–52` | Canonical path classification |
| Valid tiers, `38–64` | Boolean and non-exact integer tiers |
| Active-review replacement, `78–84` | Reload and rollback consistency |
| Reopen followed by rejection, `104–114` | Pending verification during reopen |
| Ordinary resolution, `116–132` | Inactive and escalated record resolution |
| In-memory amend depth, `134–141` | Persisted amend provenance |
| New-record batch rollback, `161–175` | Existing nested record rollback |
| Ordinary reload, `177–182` | Historical records and underscore-prefixed identifiers |
| No persistence failure tests | Failed writes, temporary-file failures, retry consistency |
| No malformed-state tests | Invalid nested structures and dangling references |

### Recommended revision order

1. Replace shallow transactional snapshots with isolated state and verify rollback under validation and persistence failures.
2. Explicitly define persisted fields and preserve all user identifiers and amendment provenance.
3. Ensure index reconstruction agrees with authoritative active-review state.
4. Make escalation and unverified-resolution transitions internally consistent.
5. Centralize input validation and canonical normalization.
6. Add regression tests for every blocker and major, including reload and failure-recovery variants.

The review excludes the explicit non-goals in `SPEC.md:53–57`. No files were edited. Real filesystem crash behavior was assessed through code inspection and simulated failures, rather than destructive crash testing.

**Verdict: NEEDS_REVISION**
