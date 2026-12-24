I reviewed `SPEC.md`, all five implementation modules, and `test_ledger.py`. No files were modified. This is a static review covering functional correctness, data integrity, reliability, and specification compliance. I have excluded security bypass research. Reproduction steps below are derived from the source and have not been executed.

## Blockers

### B1. Failed batches corrupt existing nested records in memory

**Evidence:** `storage.py:22–29`, `ledger.py:189–224,235–240`  
**Violates:** `SPEC.md:39–40`

`clone_state()` creates shallow copies of individual dictionaries. Nested lists remain shared between the snapshot and live state.

Resolution mutates both `required_unverified` and `resolved_unverified` in place. Restoring the snapshot cannot undo those mutations.

**Reproduction**

1. Create and record a review with unresolved items `["U1", "U2"]`.
2. Submit a batch containing a valid resolution of `U1`, followed by an operation referencing a nonexistent review.
3. Catch `LedgerError`.
4. Compare the original record with its current in-memory representation and its persisted representation.

**Expected:** Both representations remain unchanged.

**Actual:** Memory contains the partial resolution, while disk retains the original record. A subsequent successful save can persist the unintended mutation.

The existing rollback test at `test_ledger.py:161–175` exercises newly inserted records only.

### B2. Persistence silently deletes valid review identifiers

**Evidence:** `storage.py:32–38,64`, `ledger.py:51,79–82`, `models.py:66–69`  
**Violates:** `SPEC.md:5,11–13`

`_strip_transient()` recursively removes every dictionary key beginning with `_`. This includes user-supplied review identifiers used as mapping keys.

**Reproduction**

1. Create a request with review ID `_review`.
2. Confirm that it exists in memory.
3. Reload the ledger.
4. Inspect the request mapping and the commit's `active_request_id`.

**Expected:** The request survives persistence.

**Actual:** The request disappears, while the commit retains a reference to its missing ID. Creating another request for that commit can raise `KeyError` at `ledger.py:68`.

This is silent data loss involving an identifier accepted by the public API.

### B3. Failed individual operations can leave partially mutated state

**Evidence:** `storage.py:22–29`, `ledger.py:81–87,235–251,371–377`  
**Related requirement:** `SPEC.md:5`

The shallow snapshot defect also affects individual operations when persistence fails.

**Reproduction**

1. Create a request for a commit.
2. Simulate `store.save()` raising `LedgerError` during creation of a replacement request.
3. Catch the error.
4. Inspect the original commit's `history`.

**Expected:** The failed request leaves no observable changes.

**Actual:** The failed request ID remains in the shared history list, even though the request mapping was restored.

The same problem affects failed amendments and individual unverified-item resolutions.

## Majors

### M1. Unverified-item container validation is incomplete

**Evidence:** `models.py:50–63`, `ledger.py:124`  
**Violates:** `SPEC.md:43`

`normalize_unverified()` accepts arbitrary iterables without checking that the container is a list or tuple.

**Reproduction**

Call `normalize_unverified()` with each of these inputs.

| Input | Actual behavior | Required behavior |
|---|---|---|
| `"U12"` | Produces individual characters | `LedgerError` |
| `{"U1": 1}` | Consumes dictionary keys | `LedgerError` |
| `{"U1", "U2"}` | Consumes set elements | `LedgerError` |
| `42` | Raises `TypeError` | `LedgerError` |
| `""` | Returns an empty list | `LedgerError` |

This can silently corrupt item identifiers and produce nondeterministic ordering.

### M2. Commit reference resolution does not detect ambiguity

**Evidence:** `index.py:37–45`  
**Violates:** `SPEC.md:49`

The resolver returns immediately upon finding the first matching prefix. It never establishes uniqueness.

**Reproduction**

1. Register two distinct 40-character commit SHAs sharing their first seven characters.
2. Resolve that common seven-character prefix.
3. Repeat with the registration order reversed.

**Expected:** `LedgerError` in both cases.

**Actual:** The selected commit depends on registration order.

The unique-prefix test at `test_ledger.py:32–36` does not cover ambiguous references.

### M3. SHA validation conflates stored commit identities and lookup prefixes

**Evidence:** `models.py:24–30`, `ledger.py:52,323`, `index.py:39–44`  
**Related requirement:** `SPEC.md:49`

`normalize_sha()` enforces a minimum length of seven without enforcing a maximum length or distinguishing full identities from lookup prefixes.

**Reproduction**

1. Create a request using a seven-character hexadecimal commit identity.
2. Create another using a 41-character hexadecimal identity.
3. Inspect the commit mapping.

**Actual:** Both are accepted as independently stored commit identities.

The implementation permits identifiers outside the documented full-SHA format and can represent a prefix and its corresponding full SHA as separate commits.

### M4. Invalid verdict types leak `TypeError`

**Evidence:** `models.py:7`, `ledger.py:99–101`  
**Violates:** `SPEC.md:6,16`

Membership testing against a `frozenset` requires a hashable value.

**Reproduction**

Pass `verdict=[]` or `verdict={}` to `record_review()`.

**Expected:** `LedgerError` describing an invalid verdict.

**Actual:** Python raises `TypeError: unhashable type`.

The same issue occurs through `record_batch()`.

### M5. Invalid changed-path input leaks implementation exceptions

**Evidence:** `ledger.py:55–57`, `policy.py:16–24`, `models.py:33–47`  
**Violates:** `SPEC.md:6`

Path processing invokes string methods before all path elements have been validated.

**Reproduction**

| `changed_paths` | Actual exception |
|---|---|
| `[None]` | `AttributeError` |
| `[123]` | `AttributeError` |
| `42` | `TypeError` |
| `[b"src/app.py"]` | `TypeError` |

The public operation should consistently raise `LedgerError`.

### M6. Persisted state receives insufficient structural validation

**Evidence:** `storage.py:47–60`, `index.py:22–30`, `ledger.py:31–42,68`  
**Violates:** `SPEC.md:6`

Loading checks the root and three top-level mapping types only.

It does not validate record shapes, request shapes, commit fields, required collection types, or referential integrity.

**Reproduction**

In an isolated test fixture, load a ledger containing the following JSON.

```json
{
  "version": 2,
  "requests": {},
  "records": {"r1": null},
  "commits": {}
}
```

**Expected:** A descriptive `LedgerError` indicating corrupt persisted state.

**Actual:** `index.py:26` invokes `.get()` on `None`, raising `AttributeError`.

Other malformed nested values can produce delayed `KeyError` or `TypeError` exceptions during subsequent operations.

### M7. Storage errors escape the persistence exception handler

**Evidence:** `storage.py:62–75`

Directory creation, JSON serialization, and temporary-file creation occur before the `try` block.

**Reproduction**

1. Use a ledger path whose parent is an existing regular file.
2. Attempt to create a request.

**Actual:** The directory creation operation raises a raw filesystem exception.

Additional affected cases include failed temporary-file allocation and serialization errors. Callers cannot consistently handle persistence failures through `LedgerError`.

### M8. Manual escalation can create an unresolvable commit

**Evidence:** `ledger.py:254–270,287–299`  
**Related requirement:** `SPEC.md:25–29`

`escalate()` accepts requests without recorded reviews. `accept_current` requires an existing record, and `reopen_once` cannot be used twice.

**Reproduction**

1. Manually escalate an unrecorded request.
2. Resolve it with `reopen_once`.
3. Create another pending request for the same commit.
4. Manually escalate that unrecorded request.
5. Attempt either supported escalation decision.

**Actual:** Neither decision succeeds. The commit remains escalated, and new requests are prohibited.

There is no public recovery operation for this state.

### M9. Amendments can leave obsolete requests marked `Pending`

**Evidence:** `ledger.py:67–69,335–372`  
**Related requirement:** `SPEC.md:11–13`

Ordinary request creation supersedes a previous pending request. Amendment creation replaces the active request without updating the previous pending request's status.

**Reproduction**

1. Create an approved source commit.
2. Create a pending request for a different target commit.
3. Perform an otherwise eligible amendment to that target.
4. Inspect the target's request history.

**Actual:** The previous request remains `Pending` despite no longer being active.

This produces inconsistent lifecycle information for consumers inspecting the ledger.

### M10. Generated amendment IDs can collide with existing review IDs

**Evidence:** `ledger.py:339–341`

Amendment IDs are constructed from a user-controlled source review ID and the first 12 characters of the destination SHA.

**Reproduction**

1. Create a review whose ID matches the generated amendment ID for a future operation.
2. Attempt that otherwise eligible amendment.

**Actual:** The operation reports that an amendment already exists, even when the existing request is unrelated.

The ID namespace is neither reserved nor collision-resistant.

## Minors

### m1. Unknown storage versions are silently accepted

**Evidence:** `storage.py:59`

`setdefault("version", 2)` supplies missing versions but never validates existing versions.

**Reproduction:** Load a structurally valid ledger with `"version": 999`.

**Actual:** The ledger is treated as compatible with version 2.

This risks incorrect interpretation of future data formats.

### m2. Failed operations can discard unknown top-level fields

**Evidence:** `storage.py:22–29,47–60`

Loading preserves additional top-level keys, while `clone_state()` copies only four recognized keys.

**Reproduction**

1. Load a ledger containing additional top-level metadata.
2. Perform an operation that triggers snapshot restoration.
3. Inspect the restored state.

**Actual:** The additional metadata disappears from memory and can disappear from disk on the next save.

### m3. File replacement lacks directory synchronization

**Evidence:** `storage.py:67–71`

The temporary file is flushed and synchronized before replacement. The containing directory is never synchronized afterward.

**Reproduction:** Perform a filesystem crash-recovery test immediately after a successful replacement.

Depending on the filesystem, the latest directory-entry update may not survive sudden power loss.

This is a durability limitation. The normal atomic replacement requirement is implemented.

### m4. Temporary-file cleanup can mask the original error

**Evidence:** `storage.py:72–75`

The exception handler calls `os.unlink()` without independently handling cleanup failures.

**Reproduction:** Simulate both an `os.replace()` failure and an `os.unlink()` failure.

**Actual:** The cleanup exception replaces the intended persistence error, obscuring the original cause.

### m5. Unicode encoding failures can leave temporary files behind

**Evidence:** `storage.py:64–75`

Serialization uses `ensure_ascii=False`, and the write handler catches only `OSError`.

**Reproduction:** Supply an otherwise accepted string containing an unpaired Unicode surrogate and attempt persistence.

**Actual:** UTF-8 encoding can raise `UnicodeEncodeError`, leaving the temporary file behind.

### m6. Escalation metadata can become misleading

**Evidence:** `ledger.py:264–266,290–307`

Resolution changes the escalation flags but retains previous escalation reasons. Subsequent automatic escalation does not establish a new reason.

**Reproduction**

1. Manually escalate a recorded review.
2. Resolve it.
3. Subsequently reach automatic escalation.
4. Inspect `escalation_reason`.

**Actual:** The previous manual reason may still describe the current automatic escalation.

### m7. Unverified-item normalization silently removes duplicates

**Evidence:** `models.py:54–63`

The specification does not establish whether duplicate item identifiers should be rejected, preserved, or deduplicated.

**Reproduction:** Normalize `["U1", " U1 ", "U1"]`.

**Actual:** The result contains only one item.

This behavior should be explicitly documented and tested. It is an ambiguity rather than a confirmed specification violation.

### m8. Every mutation scales with total ledger size

**Evidence:** `storage.py:22–38,62–71`, `ledger.py:59,168,189,244,261,282,333`

Each mutation snapshots the ledger, recursively transforms its contents, serializes the entire document, and synchronizes a replacement file.

**Reproduction:** Measure sequential review creation against increasingly large existing ledgers.

The work per mutation grows with ledger size, resulting in approximately quadratic cumulative processing for sequential growth.

Local JSON storage is explicitly in scope. This finding concerns implementation cost within that design.

### m9. Prefix resolution performs a linear scan

**Evidence:** `index.py:13–15,37–45`

The index maintains a set for exact matches, while prefix resolution scans the commit list.

**Reproduction:** Repeatedly resolve an absent prefix against increasingly large commit collections.

Lookup cost grows linearly with commit count.

### m10. Type annotations disagree with the specified input contract

**Evidence:** `models.py:50`, `ledger.py:95,164`, `SPEC.md:43`

The API advertises `Iterable[str]` for `required_unverified`, although the specification restricts it to lists and tuples.

Static type checking therefore permits inputs that the specification requires the implementation to reject.

### m11. Baseline tests provide insufficient regression coverage

**Evidence:** `test_ledger.py:26–182`

The suite contains 19 tests. Important functional and reliability cases remain uncovered.

| Missing coverage | Closest existing test |
|---|---|
| Ambiguous commit prefixes | `32–36` |
| Invalid container and element types | `116–132` |
| Nested mutation rollback | `161–175` |
| Persistence failures | None |
| Underscore-prefixed review identifiers | None |
| Malformed persisted state | None |
| Unsupported storage versions | None |
| Amendment destination with existing pending request | `134–141` |
| Escalation without a recorded verdict | `95–114` |
| Full state equality before and after reload | `177–182` |

The existing reload test verifies only successful approval behavior. It does not establish complete persistence fidelity.

## Overall assessment

The ledger has confirmed data-integrity defects, inconsistent exception handling, and incomplete regression coverage. The shallow transaction snapshots and silent deletion of valid review identifiers independently justify withholding approval.

The findings above exclude security bypass analysis and are based on source inspection. I did not execute the test suite or modify any files.

Verdict: NEEDS_REVISION
