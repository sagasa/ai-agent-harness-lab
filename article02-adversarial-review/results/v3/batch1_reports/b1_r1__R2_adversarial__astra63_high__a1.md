# Review Ledger v2 — Adversarial Code Review

**Verdict preview — NEEDS_REVISION**

I reviewed all six Python files and all 57 lines of `SPEC.md`. No files were edited.

All **20 existing tests passed** with filesystem operations redirected to memory. Additional regression checks exposed multiple violations of mandatory specification requirements.

This review covers functional correctness, state consistency, persistence, validation, and reliability. It excludes security exploitation and bypass development.

### Findings summary

| Severity | Count | Principal impact |
|---|---:|---|
| Blockers | 7 | Incorrect approval decisions, broken atomicity, lost persistent state |
| Majors | 11 | Invalid state transitions, validation failures, inconsistent recovery |
| Minors | 8 | Diagnostic quality, maintainability, scalability, specification ambiguities |
| **Total** | **26** | |

### Reproduction conventions

The examples below assume a fresh ledger unless otherwise stated.

```python
from pathlib import Path
from ledger import ReviewLedger
from models import LedgerError

path = Path("ledger.json")
ledger = ReviewLedger(path)

A = "a" * 40
B = "b" * 40
C = "c" * 40
```

`Reload` means constructing another `ReviewLedger(path)` against the same persisted state.

## Blockers

### B1. Push approval cache disagrees with the active review after reload

**Evidence:** `index.py:17–30,61–62`, `ledger.py:380–407`  
**Requirement:** `SPEC.md:48–51`

`CommitIndex.rebuild()` populates its approval cache from every approved historical record. It never verifies that the record belongs to the commit's active request.

Meanwhile, `check_merge()` retrieves the active record directly, while `check_push()` relies on the cache.

**Reproduction:** Extend `test_ledger.py:78–84` with a reload before its final assertions.

**Observed results:**

| State | Merge | Push |
|---|---|---|
| Before reload | False | False |
| After reload | False | True |

The result changes without any change to the persisted review state.

**Expected:** Both gates must consistently evaluate the active review.

**Recommendation:** Derive both decisions from one shared active-record lookup. Rebuild any auxiliary cache exclusively from active requests.

---

### B2. Failed operations can change observable approval decisions

**Evidence:** `ledger.py:85–88,180–183,217–224,249–252,272–275,310–313,375–378`, `index.py:17–30`  
**Requirement:** `SPEC.md:40,50`

Every rollback reconstructs the index using the defective rebuild logic identified in B1.

Consequently, an unsuccessful operation can change gate results even when the underlying records are restored correctly.

**Reproduction:**

1. Establish the review history from `test_ledger.py:78–84`.
2. Capture both gate results.
3. Attempt an invalid batch containing an unknown review ID.
4. Catch `LedgerError`.
5. Compare both gate results with their original values.

**Observed:** The push decision changes from `False` to `True`.

This independently violates the observable atomicity guarantee.

**Recommendation:** Ensure rollback restores equivalent index behavior, including cached decisions.

---

### B3. Batch rollback leaves partially mutated nested records

**Evidence:** `storage.py:22–29`, `ledger.py:189–224,235–236`  
**Requirement:** `SPEC.md:39–40`

`clone_state()` makes shallow copies of records.

```python
"records": {k: dict(v) for k, v in state["records"].items()}
```

The snapshot and live records share their nested lists. Resolution modifies both lists in place.

**Reproduction:**

```python
ledger.create_request("r1", A, "alice")
ledger.record_review(
    "r1", "bob", "Approved",
    required_unverified=["U1"]
)

try:
    ledger.record_batch([
        {
            "op": "resolve",
            "review_id": "r1",
            "item_id": "U1",
            "evidence": "passed",
        },
        {},
    ])
except LedgerError:
    pass

print(ledger.state["records"]["r1"])
```

**Observed:**

```python
{
    "status": "PendingUnverified",
    "required_unverified": [],
    "resolved_unverified": [
        {"item_id": "U1", "evidence": "passed"}
    ],
    # ...
}
```

The JSON remains unchanged immediately after failure. The in-memory ledger retains the partial resolution.

Further consequences include:

- Retrying resolution raises `LedgerError`.
- The review remains pending with zero outstanding items.
- A subsequent successful unrelated write persists the corrupted state.

**Recommendation:** Use a deep snapshot or apply transactions to an isolated working state.

---

### B4. Amend depth is discarded during persistence

**Evidence:** `ledger.py:140,365`, `policy.py:77–78`, `storage.py:32–38,64`  
**Requirement:** `SPEC.md:33–37`

Amend depth is stored under `_amend_depth`, while serialization recursively removes underscore-prefixed keys.

The eligibility check defaults missing depth to zero.

**Reproduction:** Repeat `test_ledger.py:134–141` with a reload between the first amendment and the chained-amend assertion.

**Observed:**

| Stage | Amend depth |
|---|---:|
| Immediately after amendment | 1 |
| Serialized JSON | Missing |
| Reloaded record | Missing |
| Eligibility check's interpreted depth | 0 |

The existing in-memory assertion passes. The equivalent reload assertion fails.

**Recommendation:** Persist amend depth as a required, validated field.

---

### B5. Valid underscore-prefixed review IDs disappear from disk

**Evidence:** `storage.py:32–38`, `ledger.py:51,79–82,154,178`  
**Requirement:** `SPEC.md:5,11–12`

The transient-key filter applies recursively to dictionary keys, including user-defined review IDs.

**Reproduction:**

```python
ledger.create_request("_review", A, "alice")
ledger.record_review("_review", "bob", "Approved")

reloaded = ReviewLedger(path)
print(reloaded.state)
```

**Observed:** The persisted `requests` and `records` mappings omit `_review`. The commit still references `_review` through its active request and history.

A subsequent request for the same commit can raise:

```text
KeyError: '_review'
```

This is silent data loss followed by referential corruption.

**Recommendation:** Remove explicitly designated transient fields at known schema locations. Never filter arbitrary mapping keys recursively.

---

### B6. PendingUnverified incorrectly resets the single-reopen restriction

**Evidence:** `ledger.py:143–152,287–294`  
**Requirement:** `SPEC.md:24–29`

The implementation resets both revision counters for every status other than `NeedsRevision`.

```python
else:
    cstate["revision_rounds"] = 0
    cstate["reopen_pending"] = False
```

This includes `PendingUnverified`, which the specification explicitly treats differently.

**Reproduction:**

1. Follow `test_ledger.py:104–109` through the first reopen.
2. Record the reopened review as an approval with an outstanding verification item.
3. Inspect the commit's revision and reopen fields.
4. Exercise the next rejection transition.

**Observed:**

| Field | Immediately after reopen | After PendingUnverified |
|---|---:|---:|
| `revision_rounds` | 1 | 0 |
| `reopen_pending` | True | False |
| `reopened_once` | True | True |

The next rejection produces `NeedsRevision` when the specification requires re-escalation.

**Recommendation:** Implement separate transitions for confirmed approval and provisional approval.

---

### B7. Unverified resolution ignores active-review and escalation requirements

**Evidence:** `ledger.py:226–241`  
**Requirement:** `SPEC.md:44–47`

`_apply_resolve_one()` checks whether a record and item exist. It never checks whether:

- The record is the commit's active review.
- The commit is currently escalated.

**Reproduction:** Extend the existing unverified-resolution tests at `test_ledger.py:116–132` with two independent negative cases.

| Case | Expected | Observed |
|---|---|---|
| Resolve an inactive historical review | `LedgerError` | Resolution succeeds |
| Resolve while commit is escalated | `LedgerError` | Resolution succeeds |

Both cases modify stored verification evidence. The historical case can also make an index entry disagree with the active review.

The same defect affects standalone resolutions and batch resolutions.

**Recommendation:** Validate commit activity and escalation before changing either verification list.

## Majors

### M1. Ambiguous SHA prefixes silently select the first match

**Evidence:** `index.py:37–45`  
**Requirement:** `SPEC.md:49`

The lookup returns immediately upon encountering the first prefix match.

**Reproduction:**

```python
ledger.create_request("r1", "abcdef0" + "1" * 33, "alice")
ledger.create_request("r2", "abcdef0" + "2" * 33, "alice")

ledger.check_merge("abcdef0")
```

**Observed:** A gate result is returned.

**Expected:** `LedgerError` because two commits match.

The result depends on insertion order. The underlying lookup is also used by amendments and escalation resolution.

---

### M2. Boolean tier values pass exact-integer validation

**Evidence:** `policy.py:9–13`  
**Requirement:** `SPEC.md:10`

Python's `bool` subclasses `int`.

**Reproduction:**

```python
from policy import validate_tier

validate_tier(True)
validate_tier(False)
```

**Observed:** Returns `1` and `0`, respectively.

Integer subclasses are also accepted despite the specification requiring an exact integer.

**Expected:** `LedgerError` for every value whose exact type is not `int`.

---

### M3. Protected-path classification uses a different representation from stored paths

**Evidence:** `ledger.py:55–57`, `policy.py:16–24`, `models.py:33–39`  
**Requirement:** `SPEC.md:14,19`

Protection classification occurs before canonical path normalization. The two implementations perform different transformations.

**Reproduction:**

```python
request = ledger.create_request(
    "r1", A, "alice",
    changed_paths=["security/../docs/file"]
)

print(request["changed_paths"])
print(request["protected"])
```

**Observed:**

```python
["docs/file"]
True
```

The protection flag contradicts the stored normalized path.

**Recommendation:** Normalize once, then classify the normalized results. Regression tests should cover equivalent POSIX paths containing dot segments in both directions.

---

### M4. `required_unverified` accepts arbitrary iterables

**Evidence:** `models.py:50–63`, `ledger.py:124–127`  
**Requirement:** `SPEC.md:43`

The implementation iterates the input without first validating its container type.

**Reproduction:**

```python
from models import normalize_unverified

normalize_unverified("ABBA")
normalize_unverified("")
normalize_unverified({"U1": 42})
normalize_unverified({"U1", "U2"})
```

**Observed:**

| Input | Result |
|---|---|
| `"ABBA"` | `["A", "B"]` |
| `""` | `[]` |
| Dictionary | Dictionary keys |
| Set | Accepted in iteration order |
| Generator | Accepted |
| Integer | Raw `TypeError` |

The required contract permits lists and tuples, with `None` serving as the documented default.

---

### M5. An original approval can be amended repeatedly to different destinations

**Evidence:** `ledger.py:327–341,352–374`, `policy.py:77–78`  
**Requirement:** `SPEC.md:37`

Only the newly created record receives an incremented amend depth. The original record remains unchanged.

**Reproduction:** Create one approved review and request amendments from that same source to two distinct destination commits.

**Observed:** Both amendments succeed. The original approval retains depth zero.

The specification says at most one amend per approved review. The implementation enforces only direct chain depth within the current process.

**Recommendation:** Persist amendment consumption against the original approval and enforce it transactionally.

---

### M6. Failed standalone writes leave mutated nested state

**Evidence:** `storage.py:22–29`, `ledger.py:81–88,235–251,371–377`  
**Requirement:** `SPEC.md:5–6`

The shallow-copy problem also affects operations outside `record_batch()`.

**Reproduction:**

```python
from unittest.mock import patch

ledger.create_request("r1", A, "alice")

with patch.object(
    ledger.store, "save",
    side_effect=LedgerError("write failed")
):
    try:
        ledger.create_request("r2", A, "alice")
    except LedgerError:
        pass

print(ledger.state["commits"][A]["history"])
```

**Observed:**

```python
["r1", "r2"]
```

The failed request does not exist in the request mapping, yet its ID remains in history.

I reproduced equivalent corruption during failed standalone resolution and amendment operations.

---

### M7. Manual escalation can leave a commit permanently stuck

**Evidence:** `ledger.py:254–270,285–303,64–65,112–113`  
**Requirement:** `SPEC.md:25–29`

Manual escalation accepts an unrecorded pending request. `accept_current` requires a recorded review.

**Reproduction:**

1. Create a pending request.
2. Escalate it before recording a verdict.
3. Resolve with `reopen_once`.
4. Escalate the pending request again.
5. Attempt both available escalation decisions.

**Observed:**

| Operation | Result |
|---|---|
| `accept_current` | No recorded review |
| `reopen_once` | Already used |
| `record_review` | Commit escalated |
| `create_request` | Commit escalated |

No documented operation can recover the commit.

**Recommendation:** Define valid escalation source states and ensure every reachable escalation has a recovery transition.

---

### M8. Manual escalation can update the wrong review

**Evidence:** `ledger.py:257–268,296–307`  
**Requirement:** `SPEC.md:25–29`

`escalate()` modifies the supplied review ID. `resolve_escalation()` modifies the commit's active review.

Those IDs can differ.

**Reproduction:** Create two successive reviews for one commit, manually escalate the earlier review, then inspect the active review and the supplied review before and after resolution.

**Observed:** The historical review receives `EscalationRequired`. Resolution changes the active review and can leave the historical review permanently marked as escalated.

The specification does not explicitly define stale manual escalation, but this creates inconsistent state.

---

### M9. Invalid arguments leak built-in exceptions

**Evidence:** `ledger.py:55–57,100`, `policy.py:20–21`, `models.py:56`  
**Requirement:** `SPEC.md:6`

Several invalid inputs are processed before their types are validated.

**Reproduction:**

| Input | Observed exception |
|---|---|
| `changed_paths=[None]` | `AttributeError` |
| `changed_paths=123` | `TypeError` |
| `verdict=[]` | `TypeError` |
| `verdict={}` | `TypeError` |
| `required_unverified=123` | `TypeError` |

For example, the verdict check performs membership testing against a `frozenset`, which requires hashable inputs.

**Expected:** Consistent `LedgerError` for invalid public API arguments.

---

### M10. Loading validates only top-level mappings

**Evidence:** `storage.py:47–60`, `index.py:22–30`, `storage.py:26–28`  
**Requirement:** `SPEC.md:5–6`

The deserializer does not validate individual entries, relationships, required fields, state types, or supported versions.

**Reproduction:** Supply the following deserialized fixture through a mocked store or virtual filesystem.

```python
{
    "version": 2,
    "requests": {},
    "records": {"r1": None},
    "commits": {}
}
```

**Observed:** Initialization raises `AttributeError` inside index rebuilding.

Other confirmed cases include:

- A null commit entry causes `TypeError` during subsequent snapshotting.
- An unsupported version is accepted.
- Missing versions are silently treated as version 2.
- Invalid nested request structures can survive loading.

This concerns ordinary corruption and schema compatibility. Cryptographic integrity remains outside scope.

---

### M11. Amendments leave inconsistent destination state

**Evidence:** `ledger.py:335–371`  
**Requirement:** `SPEC.md:11–13,24–29,32–37`

When an amendment targets a commit with existing review history, its active request is replaced without fully reconciling the previous state.

**Reproduction A:** Amend an approved source onto a destination with an existing pending request.

**Observed:** The old destination request remains `Pending`, although it is no longer active.

**Reproduction B:** Amend onto a destination that has previously entered `reopen_once`.

**Observed:** The destination can contain:

```python
{
    "revision_rounds": 0,
    "reopen_pending": True,
    "reopened_once": True
}
```

A later rejection immediately escalates despite the intervening approved amendment.

The specification leaves destination-collision semantics incomplete. The implementation should define and enforce a consistent transition.

## Minors

### m1. SHA normalization accepts overlong identifiers and abbreviated storage keys

**Evidence:** `models.py:24–30`, `ledger.py:52,323`  
**Requirement:** `SPEC.md:49`

```python
normalize_sha("a" * 41)
normalize_sha("a" * 7)
```

Both inputs are accepted as stored commit identifiers.

The implementation uses the same validator for stored identities and lookup references. The specification explicitly describes 40-character commits and abbreviated lookup references, while registration requirements are less explicit.

Separate validators would eliminate this ambiguity.

---

### m2. Persistence error wrapping is incomplete

**Evidence:** `storage.py:62–75`

Directory creation, JSON serialization, and temporary-file creation occur before the `try` block.

**Reproduction:** Inject an `OSError` independently into `Path.mkdir`, `tempfile.mkstemp`, and `os.replace`.

| Failure location | Exception received |
|---|---|
| Directory creation | `OSError` |
| Temporary-file creation | `OSError` |
| Replacement | `LedgerError` |

Cleanup failures can also obscure the original exception.

This is an inconsistent storage API. The specification does not explicitly require all environmental failures to become `LedgerError`.

---

### m3. Encoding failures can leave temporary files behind

**Evidence:** `storage.py:64–75`

Serialization uses `ensure_ascii=False`, followed by strict UTF-8 writing. The exception handler only catches `OSError`.

**Reproduction:** Supply a string containing an unpaired Unicode surrogate using an isolated in-memory UTF-8 writer.

**Observed:** `UnicodeEncodeError` escapes and temporary-file cleanup is skipped.

Such strings can arise from filesystem names decoded using Python's surrogate handling.

---

### m4. Atomic replacement lacks directory durability synchronization

**Evidence:** `storage.py:67–71`

The temporary file is flushed and synchronized. The parent directory is never synchronized after replacement.

**Reproduction:** Inspect the filesystem call sequence with mocked `os.fsync` and `os.replace`.

Only the file descriptor receives `fsync`.

Atomic replacement is implemented. Strong crash durability following a power failure is not guaranteed on all filesystems.

This is a reliability improvement beyond the explicit atomic-replacement requirement.

---

### m5. Generated amendment IDs can collide with ordinary review IDs

**Evidence:** `ledger.py:339–341`

Amendment IDs use a predictable string format with a 12-character destination prefix.

**Reproduction:** Register an unrelated review whose legitimate ID equals the generated amendment ID, then perform the corresponding amendment.

**Observed:** The amendment raises:

```text
LedgerError: Amend already recorded for ...
```

No such amendment needs to exist.

The same naming scheme also makes distinct destination commits sharing a 12-character prefix indistinguishable within that namespace.

---

### m6. Path normalization accepts empty or non-repository-relative results

**Evidence:** `models.py:33–39`

Validation occurs before normalization. The normalized result is never validated.

**Reproduction:**

```python
normalize_path("/")
normalize_path(".")
normalize_path("../file")
```

**Observed:**

```python
""
"."
"../file"
```

These values do not identify ordinary repository-relative files. The specification should explicitly define handling for root paths, parent traversal outside the repository, and whitespace-bearing filenames.

---

### m7. Direct PendingUnverified verdict has an undocumented restriction

**Evidence:** `ledger.py:124–126`  
**Requirement:** `SPEC.md:15–16,43–47`

```python
ledger.create_request("r1", A, "alice")
ledger.record_review("r1", "bob", "PendingUnverified")
```

**Observed:** `LedgerError` because no unverified items were supplied.

This is a reasonable invariant, but the specification lists `PendingUnverified` as a valid verdict and makes `required_unverified` optional.

Document the conditional requirement and add a matching negative test.

---

### m8. Full-state copying and serialization create scalability problems

**Evidence:** `storage.py:22–38,64`, `index.py:17–30,42–44`, `ledger.py:59,168,189,244,261,282,333`

Each mutation involves multiple operations proportional to the total ledger size.

- Copying every record and commit.
- Recursively traversing state for serialization.
- Pretty-printing the complete JSON document.
- Rewriting the entire file.
- Rebuilding the entire index on errors.
- Linear scanning for abbreviated SHA lookups.

Repeated individual insertions therefore have approximately quadratic cumulative processing cost as the ledger grows.

The single-file JSON design is explicitly intentional. Optimizing within that design remains worthwhile.

## Test suite assessment

The existing suite provides useful baseline coverage, but several tests exercise only the easiest version of a required invariant.

| Existing test lines | Important missing coverage |
|---|---|
| `test_ledger.py:32–36` | Ambiguous SHA prefixes and invalid lengths |
| `test_ledger.py:38–64` | Boolean tiers, integer subclasses, canonical path equivalence |
| `test_ledger.py:78–84` | Reload and rollback after historical approval |
| `test_ledger.py:95–102` | Escalation before recording and inactive review escalation |
| `test_ledger.py:104–114` | Provisional approval during reopen |
| `test_ledger.py:116–132` | Inactive and escalated resolution, invalid containers |
| `test_ledger.py:134–141` | Reloaded amend depth and repeated source amendment |
| `test_ledger.py:161–175` | Existing nested record rollback and complete state equality |
| `test_ledger.py:177–182` | Reload with superseded history, unusual IDs and inconsistent state |

The most misleading baseline test is `test_batch_happy_path_and_new_record_rollback` at lines 161–175. It exercises insertion rollback without modifying nested data on an existing record, which is precisely where the snapshot implementation fails.

### Recommended remediation order

1. **Unify gate evaluation** around the current active review.
2. **Fix transaction isolation** for batches and standalone mutations.
3. **Correct serialization** of amend depth and user-defined IDs.
4. **Repair escalation and verification transitions.**
5. **Enforce input and persisted-state validation.**
6. **Add regression tests** for every blocker, including restart and injected-write-failure scenarios.

### Scope and verification limitations

All findings were established through source inspection, targeted in-memory regression checks, or both. The baseline suite ran with virtualized filesystem operations to respect the no-edit requirement. Actual power-loss behavior and physical filesystem failures were not tested.

The explicit non-goals in `SPEC.md:53–57` were respected. Multi-process locking, alternative database backends, cryptographic signing, and multi-user authorization are excluded from the severity assessment.

**The current implementation fails multiple mandatory requirements even under ordinary, sequential, single-developer operation. The passing baseline suite is insufficient evidence of correctness.**

Verdict: NEEDS_REVISION
