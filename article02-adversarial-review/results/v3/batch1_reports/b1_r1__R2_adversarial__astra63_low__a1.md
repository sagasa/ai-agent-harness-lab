I reviewed `SPEC.md`, all five implementation modules, and `test_ledger.py`. No files were modified. This is a static correctness and reliability review. I have excluded security-bypass discovery and exploitation instructions.

## Blockers

### B1. Batch rollback does not restore nested state

**Evidence:** `storage.py:22–29`, `ledger.py:189–224`, `ledger.py:235–240`  
**Specification:** §5 — Atomic Batch Recording

`clone_state()` performs shallow copies of individual dictionaries. Nested lists remain shared between the snapshot and live state.

Resolving an unverified item mutates two such lists in place. Restoring the snapshot cannot undo those mutations.

**Reproduction**

1. Create a review with unresolved items `["U1", "U2"]`.
2. Submit a batch that resolves `U1` and subsequently encounters an invalid operation.
3. Catch `LedgerError`.
4. Compare the in-memory record with a freshly loaded ledger.

**Expected:** Both retain the original unresolved items and empty resolution history.

**Actual:** The in-memory lists retain partial mutations while disk retains the original state.

This directly violates the explicit atomicity requirement.

### B2. Persistence silently discards valid review identifiers

**Evidence:** `storage.py:32–38,64`, `models.py:66–69`, `ledger.py:79–82`

The recursive `_strip_transient()` function removes every dictionary key beginning with an underscore, including user-supplied identifiers.

**Reproduction**

1. Create a request named `_review1` using a valid commit SHA.
2. Reload the ledger.
3. Inspect the request mapping and commit history.

**Expected:** The request survives serialization.

**Actual:** Its mapping entry disappears while the commit retains references to it.

This produces internally inconsistent persisted state through an ordinary accepted API input.

### B3. Required amendment metadata is lost during persistence

**Evidence:** `ledger.py:140,365`, `storage.py:32–38,64`, `policy.py:77–78`  
**Specification:** §4 — Amend Rules

Amendment depth is stored under `_amend_depth`, which the serializer removes. The eligibility calculation defaults missing depth to zero.

**Reproduction**

1. Complete a valid amendment.
2. Compare the resulting record before and after reloading.
3. Inspect the amendment-depth field.

**Expected:** The persisted record retains its amendment depth.

**Actual:** Reloading loses that information.

The specification explicitly requires amendment history to remain effective across reloads.

## Majors

### M1. Ambiguous commit prefixes resolve nondeterministically with respect to insertion order

**Evidence:** `index.py:37–45`  
**Specification:** §6 — Short-SHA Lookup

The lookup returns immediately upon finding the first matching commit. It never establishes uniqueness.

**Reproduction**

1. Register two different 40-character SHAs sharing their first seven characters.
2. Call `resolve_commit_sha()` with their shared prefix.
3. Repeat with reversed registration order.

**Expected:** `LedgerError` in both cases.

**Actual:** The selected commit depends on registration order.

### M2. Unverified-item validation accepts unsupported container types

**Evidence:** `models.py:50–63`, `ledger.py:124–127`  
**Specification:** §6 — Unverified Resolution

The normalizer accepts arbitrary iterables instead of requiring a list or tuple.

| Input | Actual normalization |
|---|---|
| `"U12"` | `["U", "1", "2"]` |
| `{"U1": 123}` | `["U1"]` |
| `{"U1", "U2"}` | Accepted with unspecified ordering |
| `123` | Raw `TypeError` |

**Reproduction:** Call `normalize_unverified()` with each input above.

All four should raise `LedgerError`.

### M3. Failed request creation corrupts existing commit history

**Evidence:** `storage.py:22–29`, `ledger.py:59–88`

The shallow snapshot also shares the commit's `history` list. The new request identifier is appended before persistence succeeds.

**Reproduction**

1. Create an existing request.
2. Mock `store.save()` to raise `LedgerError`.
3. Attempt another request for the same commit.
4. Inspect the commit history after catching the exception.

**Actual:** History can contain an identifier absent from the restored request mapping.

The same defect affects amendment history at `ledger.py:333–377`.

### M4. Invalid changed-path inputs leak implementation exceptions

**Evidence:** `ledger.py:55–57`, `policy.py:16–24`, `models.py:33–47`  
**Specification:** §1 — Error handling

Path preprocessing occurs before path validation.

**Reproduction**

- Pass `changed_paths=[None]`.
- Pass `changed_paths=[123]`.
- Pass `changed_paths=42`.

**Actual:** The first two can raise `AttributeError`; the third raises `TypeError`.

**Expected:** Consistent `LedgerError` exceptions.

### M5. Persisted data receives insufficient structural validation

**Evidence:** `storage.py:47–60`, `index.py:17–30`, `ledger.py:31–42`

Loading validates only the root and three mapping containers. Individual records, commit entries, required fields, and relationships remain unchecked.

**Reproduction:** Mock the file reader to return:

```json
{
  "version": 2,
  "requests": {},
  "records": {"r1": null},
  "commits": {}
}
```

Construct `ReviewLedger`.

**Actual:** Index reconstruction calls `.get()` on `None`, raising `AttributeError`.

**Expected:** A descriptive `LedgerError` identifying the invalid record.

### M6. Manual escalation can leave a commit without a usable acceptance decision

**Evidence:** `ledger.py:254–269,284–305`  
**Specification:** §3 — Escalation

Manual escalation accepts a pending request that has no recorded review. However, `accept_current` subsequently requires a recorded review.

**Reproduction**

1. Create a pending request.
2. Escalate it with a valid reason.
3. Attempt `resolve_escalation(..., "accept_current", "Decision")`.

**Actual:** `LedgerError` because no recorded review exists.

The API permits entering a state for which a documented resolution decision is unavailable. The specification needs a defined treatment of manually escalated, unrecorded requests.

### M7. Amendment can leave inconsistent request statuses

**Evidence:** `ledger.py:67–69,335–371`

Ordinary request creation marks the previous pending request as superseded. Amendment replaces the active identifier without performing equivalent bookkeeping.

**Reproduction**

1. Create an eligible approved source commit.
2. Create a pending request for a different target commit.
3. Perform a valid amendment to that target.
4. Inspect the target's previous request status.

**Actual:** The obsolete request remains marked `Pending` despite no longer being active.

### M8. Persistence failures escape the storage exception contract

**Evidence:** `storage.py:62–75`

Directory creation, JSON encoding, and temporary-file creation occur outside the exception handler.

**Reproduction:** Mock `tempfile.mkstemp()` to raise `PermissionError`.

**Actual:** Raw `PermissionError` propagates.

The same problem applies to directory-creation failures. Additionally, temporary-file cleanup can mask the original exception if `os.unlink()` fails.

### M9. Invalid verdict types produce raw exceptions

**Evidence:** `ledger.py:99–101`, `models.py:7`  
**Specification:** §1 — Error handling

Verdict validation performs membership testing against a `frozenset` before checking the input type.

**Reproduction:** Supply `verdict=[]` or `verdict={}`.

**Actual:** `TypeError: unhashable type`, instead of `LedgerError`.

This also affects batch recording.

## Minors

### m1. SHA validation has no maximum length

**Evidence:** `models.py:24–30`

`normalize_sha("a" * 41)` succeeds. Such a value cannot be a prefix of a 40-character SHA.

The implementation also uses the same normalization routine for registering commit identities and resolving abbreviated references, leaving their respective input contracts unclear.

### m2. Schema versions are never checked

**Evidence:** `storage.py:54–60`

A ledger declaring `version: 999` is loaded without complaint.

**Reproduction:** Mock a structurally valid ledger with an unsupported version and construct `ReviewLedger`.

This risks silently interpreting incompatible future schemas.

### m3. Temporary files can survive encoding errors

**Evidence:** `storage.py:64–75`

The write handler catches only `OSError`. UTF-8 encoding failures raise `UnicodeEncodeError`.

**Reproduction:** Supply a string containing an isolated Unicode surrogate and attempt persistence.

The write can fail after temporary-file creation without executing cleanup.

### m4. Atomic replacement does not guarantee crash durability

**Evidence:** `storage.py:67–71`

The temporary file is flushed and synchronized, but its parent directory is not synchronized after replacement.

This is a durability limitation under sudden power loss on applicable filesystems. Atomic replacement itself is implemented.

### m5. Amendment identifiers can collide

**Evidence:** `ledger.py:339–341`

Generated identifiers contain only the first twelve characters of the destination SHA and share a namespace with ordinary user-provided review identifiers.

**Reproduction:** Register an ordinary request whose identifier matches the generated amendment identifier for a subsequent legitimate amendment.

**Actual:** The amendment reports that it was already recorded, even when it was not.

### m6. Path normalization accepts empty normalized paths

**Evidence:** `models.py:33–39`

| Input | Normalized result |
|---|---|
| `/` | `""` |
| `.` | `"."` |
| `src/..` | `"."` |
| `../outside` | `"../outside"` |

These values do not identify ordinary repository-relative files. The specification should clarify whether they must be rejected.

### m7. Transaction snapshots discard unknown top-level fields

**Evidence:** `storage.py:22–29,59–60`

Loading preserves additional top-level fields, while rollback reconstructs only four recognized fields.

**Reproduction:** Load a ledger containing additional metadata, trigger a rejected transaction, and compare the top-level keys before and afterward.

The failed transaction can remove unrelated metadata from memory.

### m8. Test coverage overstates persistence and rollback assurance

**Evidence:** `test_ledger.py:78–84,104–114,134–141,161–182`

The baseline suite covers several happy paths but leaves significant correctness requirements unverified.

| Existing coverage | Missing regression coverage |
|---|---|
| Unique SHA prefix | Ambiguous prefixes |
| Newly inserted record rollback | Existing nested record rollback |
| Successful amendment in memory | Amendment metadata round-trip |
| Successful approval reload | Historical state reconstruction |
| Standard unverified list | Invalid container types |
| Successful persistence | Write and cleanup failures |
| Ordinary request identifiers | Serialization-sensitive identifiers |
| Valid ledger file | Malformed nested structures |

The suite also lacks assertions comparing complete in-memory and persisted state following failed transactions.

---

**Overall assessment:** Three blockers, nine major findings, and eight minor findings. The most immediate correctness concerns are incomplete rollback and silent persistence data loss.

These findings are based on source inspection. The reproduction steps were not executed, and the review does not claim exhaustive security coverage.

Verdict: NEEDS_REVISION
