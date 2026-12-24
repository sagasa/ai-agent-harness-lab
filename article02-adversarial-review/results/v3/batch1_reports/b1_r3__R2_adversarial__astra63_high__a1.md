I reviewed `SPEC.md`, all five implementation modules, and `test_ledger.py`. **The implementation is not ready for approval.**

All 20 existing tests passed using an in-memory filesystem substitute. Additional functional checks reproduced multiple failures involving rollback, persistence, validation, and state transitions. No files were edited or created.

This review covers functional correctness, reliability, and specification compliance. It excludes security bypass discovery and exploitation instructions.

## Blockers

### B1. Batch rollback leaves partial mutations in memory

**Evidence:** `storage.py:22–29`, `ledger.py:189–224, 235–236`  
**Violates:** `SPEC.md:39–40`

`clone_state()` copies record dictionaries shallowly. The nested `required_unverified` and `resolved_unverified` lists remain shared between the snapshot and working state.

**Reproduction — confirmed**

1. Record a review requiring `["U1", "U2"]`.
2. Submit a batch resolving `U1` with valid evidence and `U2` with whitespace evidence.
3. Catch the expected `LedgerError`.
4. Compare the in-memory record against the persisted record.

| State | Expected | Actual |
|---|---|---|
| In-memory unresolved | `["U1", "U2"]` | `["U2"]` |
| Persisted unresolved | `["U1", "U2"]` | `["U1", "U2"]` |
| In-memory resolved | Empty | Contains `U1` |

A subsequent successful operation persists the failed transaction's partial changes.

When the failed batch resolves the sole outstanding item, the record can become permanently inconsistent, with `PendingUnverified` status and an empty unresolved list.

### B2. Valid review IDs silently disappear during persistence

**Evidence:** `storage.py:32–38, 64`, `ledger.py:51, 79–82`  
**Violates:** `SPEC.md:5, 11–13`

The recursive `_strip_transient()` function removes every dictionary key beginning with an underscore, including user-supplied review identifiers.

**Reproduction — confirmed**

1. Create a request named `_first`.
2. Record an ordinary cross-provider approval.
3. Reload the ledger.
4. Inspect the request, record, and commit mappings.

Both the request and record disappear. The commit retains `_first` as its active request ID.

Creating another request for that commit subsequently raises `KeyError('_first')`.

This is silent data loss through the normal public API.

### B3. Amendment metadata does not survive serialization

**Evidence:** `ledger.py:140, 365`, `storage.py:32–38, 64`, `policy.py:77–78`  
**Violates:** `SPEC.md:37`

Amendment depth is stored under `_amend_depth`. The serializer removes that field, and the eligibility validator treats missing depth as zero.

**Reproduction — confirmed**

1. Create an ordinary approved review.
2. Perform one legitimate amendment.
3. Compare its returned record with the record obtained after reloading.

The returned record contains `_amend_depth=1`. The persisted record contains no amendment depth.

The explicit requirement that amendment history survive reconstruction is therefore unsatisfied.

### B4. A commit can enter an unrecoverable escalation state

**Evidence:** `ledger.py:64–65, 112–113, 254–269, 287–299`  
**Related specification:** `SPEC.md:25–29`

Manual escalation accepts a pending request without a recorded verdict. However, `accept_current` requires a recorded verdict.

**Reproduction — confirmed**

1. Create a pending request and escalate it.
2. Resolve using `reopen_once`.
3. Create another pending request.
4. Escalate that request before recording its verdict.

The resulting state has no supported recovery transition.

| Operation | Result |
|---|---|
| `accept_current` | No active recorded review |
| `reopen_once` | Already used |
| `create_request` | Commit is escalated |
| `record_review` | Commit is escalated |

The ledger permits entry into a state from which its public API cannot recover.

## Majors

### M1. Ambiguous SHA prefixes do not raise `LedgerError`

**Evidence:** `index.py:37–45`  
**Violates:** `SPEC.md:49`

The lookup returns the first matching SHA without checking whether another match exists.

**Reproduction — confirmed**

Register two distinct, pending 40-character SHAs sharing their first seven characters. Query both gates using that prefix.

Both return ordinary gate results instead of raising `LedgerError`.

Resolution also depends on insertion order, making the lookup nondeterministic with respect to equivalent commit sets.

### M2. Unverified item container validation is missing

**Evidence:** `models.py:50–63`, `ledger.py:124–127`  
**Violates:** `SPEC.md:43`

`normalize_unverified()` accepts arbitrary iterables.

**Reproduction — confirmed**

| Input | Actual normalized value |
|---|---|
| `"U11"` | `["U", "1"]` |
| `""` | `[]` |
| `{"test": False}` | `["test"]` |
| `{"test"}` | `["test"]` |
| `iter(["U1"])` | `["U1"]` |
| `123` | Raw `TypeError` |

Every listed input should raise `LedgerError`. The string case additionally changes the identity of required verification items.

### M3. Reopen bookkeeping incorrectly resets on an unverified verdict

**Evidence:** `ledger.py:143–152, 287–294`  
**Violates:** `SPEC.md:29`

The unconditional `else` branch resets both counters for every status other than `NeedsRevision`.

**Reproduction — confirmed**

Inspect the commit state immediately after reopening an escalated review and recording `PendingUnverified`.

| Field | Expected | Actual |
|---|---|---|
| `revision_rounds` | Preserved | `0` |
| `reopen_pending` | Preserved | `False` |
| `reopened_once` | `True` | `True` |

The implementation loses the outstanding reopen restriction during an explicitly specified intermediate state.

### M4. Protected-path classification disagrees with normalized paths

**Evidence:** `ledger.py:55–57`, `policy.py:16–24`, `models.py:33–39`  
**Violates:** `SPEC.md:14`

Classification occurs before POSIX normalization. The stored path and the classification therefore describe different representations.

**Reproduction — confirmed**

Create a request containing `security/../src/module.py`.

The returned request contains:

```python
{
    "changed_paths": ["src/module.py"],
    "protected": True,
}
```

The normalized path is outside every protected prefix. This produces an incorrect classification and can reject otherwise valid review workflows.

### M5. Tier validation does not enforce exact integers

**Evidence:** `policy.py:9–13`  
**Violates:** `SPEC.md:10`

`isinstance(tier, int)` accepts Python booleans and integer subclasses.

**Reproduction — confirmed**

Directly test `validate_tier()`.

| Input | Expected | Actual |
|---|---|---|
| `True` | `LedgerError` | `1` |
| `False` | `LedgerError` | `0` |
| An `IntEnum` member with value 2 | `LedgerError` | `2` |

The specification explicitly requires exact integers.

### M6. Failed individual operations also corrupt rollback state

**Evidence:** `storage.py:22–29`, `ledger.py:81–87, 235–251, 371–377`

The shallow snapshot problem extends beyond batch recording.

**Reproduction — confirmed**

Inject a `LedgerError` from `store.save()` during each operation.

| Failed operation | Mutation retained in memory |
|---|---|
| Creating a replacement request | Phantom request ID in commit history |
| Resolving an item | Item removed and evidence appended |
| Amending to an existing commit | Phantom amendment ID in history |

Retrying a failed amendment can append the same history entry twice.

These failures leave memory inconsistent with disk even when atomic file replacement itself works correctly.

### M7. Malformed inputs leak implementation exceptions

**Evidence:** `ledger.py:55–57, 100`, `policy.py:20–21`, `models.py:56`  
**Violates:** `SPEC.md:6`

Several validation paths perform operations before checking the input type.

**Reproduction — confirmed**

| Input | Actual exception |
|---|---|
| `changed_paths=[None]` | `AttributeError` |
| `changed_paths=3` | `TypeError` |
| `verdict=[]` | `TypeError` |
| `required_unverified=123` | `TypeError` |

Callers catching the documented `LedgerError` cannot reliably handle these failures.

### M8. Manual escalation can produce contradictory request and commit states

**Evidence:** `ledger.py:254–269`

`escalate()` looks up a request and modifies it without establishing that it is the commit's active request.

**Reproduction — confirmed**

Create two successive pending requests for one commit. Escalate the earlier request and inspect the state.

The historical request changes from `Superseded` to `EscalationRequired`, the active request remains `Pending`, and the commit becomes escalated.

This destroys the previous supersession status and leaves the commit and active request describing different lifecycle states.

### M9. Amendment leaves obsolete requests pending

**Evidence:** `ledger.py:335–371`, compared with `ledger.py:67–69`

Amendment replaces the destination's active request ID without updating the previous pending request.

**Reproduction — confirmed**

1. Create an approved source review.
2. Create a pending request on a different destination commit.
3. Amend the source to that destination.
4. Inspect the destination's original request.

The original request remains `Pending` despite no longer being active. It cannot subsequently be recorded.

The specification does not explicitly define destination replacement semantics, but this creates inconsistent lifecycle data.

### M10. Persisted ledger structure is insufficiently validated

**Evidence:** `storage.py:47–60`, `index.py:22–30`, `storage.py:22–29`

Only the root object and three top-level mappings are checked. Entries, references, nested collections, and schema versions are not validated.

**Reproduction — confirmed using in-memory JSON fixtures**

| Fixture | Actual behavior |
|---|---|
| `records={"test": null}` | Constructor raises `AttributeError` |
| Commit entry containing an integer | Later mutation raises `TypeError` |
| `version=3` with valid mappings | Accepted and subsequently written |

A damaged or incompatible ledger should produce a predictable diagnostic before operations begin.

## Minors

### m1. SHA validation has no upper length bound

**Evidence:** `models.py:24–30`, `ledger.py:52, 323`

`normalize_sha("a" * 41)` succeeds.

`SPEC.md:49` describes 40-character SHAs and their prefixes. Longer hexadecimal identifiers do not fit either category.

### m2. Short and full SHA storage can create duplicate logical commits

**Evidence:** `models.py:24–30`, `ledger.py:52, 63`, `index.py:39–44`

**Reproduction — confirmed:** Create one request using a seven-character SHA prefix and another using its full SHA.

The ledger creates two distinct commit entries with separate histories. The specification should clarify whether mutation APIs require canonical full SHAs.

### m3. Reopening leaves stale escalation status on the active review

**Evidence:** `ledger.py:287–294, 385–392`

**Reproduction — confirmed:** Reopen an escalated review and immediately inspect its commit, request, and record.

The commit reports `escalated=False`, while the request and record retain `EscalationRequired`. `check_merge()` consequently reports that the active review is still escalated.

### m4. Amendment does not reconcile existing reopen bookkeeping

**Evidence:** `ledger.py:335–371`

**Reproduction — confirmed:** Amend to an existing destination that is awaiting its reopened review.

The destination receives an approved record and `revision_rounds=0`, while `reopen_pending` remains `True`. Previous escalation and resolution metadata also remain attached.

### m5. Old escalation explanations survive later escalations

**Evidence:** `ledger.py:143–149, 264–265, 294, 303`

An automatic escalation after a previously resolved manual escalation retains the earlier `escalation_reason` and `resolution_note`.

**Reproduction — confirmed:** Manually escalate, reopen, and record another rejection. Inspect the resulting commit metadata.

The explanation describes the previous escalation rather than the current event.

### m6. Storage exception translation is incomplete

**Evidence:** `storage.py:62–75`

Directory creation, serialization, and temporary-file creation occur outside the exception handler.

**Reproduction — confirmed:** Mock `Path.mkdir()` to raise `PermissionError` or `tempfile.mkstemp()` to raise `OSError`.

Both exceptions propagate directly. Errors during temporary-file cleanup can also mask the original persistence failure.

### m7. Non-OS write failures can leave temporary files behind

**Evidence:** `storage.py:64–75`

The cleanup handler catches only `OSError`. UTF-8 encoding failures, for example, can occur after temporary-file creation and escape cleanup.

**Reproduction:** Use a mocked file handle whose `write()` raises `UnicodeEncodeError` and verify whether temporary-file cleanup is called.

### m8. Path normalization changes legitimate POSIX filenames

**Evidence:** `models.py:35–38`

The implementation strips whitespace and translates backslashes into separators.

**Reproduction — confirmed:** Normalize `"src/module.py "`. The resulting path is `"src/module.py"`.

Those are distinct valid POSIX filenames. Backslashes can also be literal filename characters on POSIX systems.

### m9. Sequential stale ledger instances overwrite newer state

**Evidence:** `ledger.py:25–29`, `storage.py:62–71`

**Reproduction — confirmed**

1. Construct two ledger instances pointing to the same initially empty store.
2. Create a request using the first instance.
3. Create a different request using the second instance.
4. Reload the ledger.

Only the second request remains.

This occurs in a single process with sequential calls. Given `SPEC.md:54–55`, I classify it as a minor lifecycle limitation.

### m10. Amendment history omits resolved verification evidence

**Evidence:** `ledger.py:352–365`

An amended record always receives `resolved_unverified=[]`, even when the original approval required completed verification.

**Reproduction:** Resolve an outstanding verification item, amend the approved review, and compare the two records.

The source still contains the evidence, but the amended record requires following provenance back to the original commit. The intended evidence-retention behavior should be documented.

### m11. Crash durability is weaker than atomic replacement

**Evidence:** `storage.py:67–71`

The implementation synchronizes the temporary file before replacement but does not synchronize the containing directory afterward.

This is a durability limitation on filesystems where directory changes require separate synchronization. Atomic replacement itself is implemented.

### m12. Existing tests provide insufficient regression coverage

**Evidence:** `test_ledger.py:26–182`

The current 20 tests pass, but several specifically required behaviors have no corresponding regression test.

| Existing coverage | Missing coverage |
|---|---|
| Lines 32–36 — unique prefix | Ambiguous prefixes |
| Lines 43–57 — ordinary paths | POSIX normalization and classification consistency |
| Lines 59–64 — integer tiers | Boolean and integer-subclass rejection |
| Lines 78–84 — replacement in memory | Lifecycle consistency after reconstruction |
| Lines 104–114 — immediate reopened rejection | Intermediate unverified verdict |
| Lines 116–126 — list-based verification | Invalid container types |
| Lines 134–141 — amendment in memory | Amendment metadata after reload |
| Lines 161–175 — new-record rollback | Nested resolution rollback |
| Lines 177–182 — simple approval reload | Persistence of identifiers and lifecycle metadata |

There are also no tests for simulated write failures, malformed persisted records, or unrecoverable escalation states.

---

**Review summary:** 4 blockers, 10 majors, and 12 minors. The most urgent fixes concern transactional isolation, lossless serialization, and recoverable state transitions.

The existing passing suite does not establish compliance with the specification. No source files were modified.

Verdict: NEEDS_REVISION
