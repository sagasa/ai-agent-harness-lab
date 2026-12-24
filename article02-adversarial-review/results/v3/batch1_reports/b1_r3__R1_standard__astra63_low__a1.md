All 20 existing tests pass, but the implementation has several correctness issues that violate `SPEC.md`, including cases where a push can be incorrectly authorized. **I would not merge this version.**

## Blockers

1. **Historical approvals can authorize pushes after reload** — `index.py:17–30`, `ledger.py:402–407`  
   `CommitIndex.rebuild()` caches historical approvals without checking the active request. Approve a commit, create a replacement review, record `NeedsRevision`, then reload. `check_merge()` rejects the commit, but `check_push()` can allow it.

2. **Protected-path normalization bypass** — `ledger.py:55–57`, `policy.py:16–24`  
   Protection is calculated before path normalization. Paths such as `./security/policy.py` and `src/../auth/login.py` bypass the tier-1 same-provider restriction.

3. **Batch rollback is not atomic** — `storage.py:22–29`, `ledger.py:185–224, 235–236`  
   `clone_state()` shallow-copies records, leaving nested lists shared. If a batch resolves an existing unverified item and a subsequent operation fails, the resolution survives in memory despite rollback. Disk and memory can diverge.

4. **Chained amendments become possible after reload** — `storage.py:32–38`, `policy.py:77–78`, `ledger.py:365`  
   `_strip_transient()` removes `_amend_depth` during persistence. Reloading defaults the depth to zero, allowing another amendment in violation of §4.

5. **Unverified resolution accepts stale and escalated reviews** — `ledger.py:226–241`  
   `_apply_resolve_one()` checks neither active request identity nor escalation state. Resolving a superseded review can promote it to `Approved` and populate the push cache with that historical approval.

6. **Ambiguous SHA prefixes silently select a commit** — `index.py:37–45`  
   The resolver returns the first matching SHA instead of rejecting multiple matches. Both gates can therefore evaluate the wrong commit.

## Majors

1. **`PendingUnverified` defeats the single-reopen restriction** — `ledger.py:143–152`  
   Every non-rejection resets `revision_rounds` and clears `reopen_pending`. After `reopen_once`, an unverified approval followed by a replacement rejection incorrectly grants another round before escalation.

2. **Boolean tiers are accepted** — `policy.py:9–13`  
   Python treats `bool` as a subclass of `int`. Consequently, `True` becomes tier 1 and `False` becomes tier 0, violating the exact-integer requirement.

3. **Invalid `required_unverified` containers are accepted** — `models.py:50–63`  
   The normalizer accepts arbitrary iterables. A bare string such as `"U12"` becomes three separate identifiers. Dictionaries, sets, and generators are also accepted despite the list/tuple requirement.

4. **An original approval can be reused for multiple amendments** — `ledger.py:326–373`  
   Only the destination record receives an incremented amendment depth. After `A → B`, the same source approval can still authorize `A → C`, violating the one-amend-per-approved-review limit.

5. **Persistence can silently discard valid review IDs** — `storage.py:32–38`  
   Recursive underscore-key removal also applies to user-provided dictionary keys. A valid review ID such as `_review1` disappears from requests and records after reload, leaving a dangling active request.

## Minors

1. **Inconsistent exception types** — `ledger.py:55, 99`, `policy.py:21`, `models.py:56`  
   Some malformed inputs raise `TypeError` or `AttributeError` instead of the required `LedgerError`. Examples include non-string path elements, unhashable verdicts, and non-iterable unverified values.

2. **SHA validation lacks an upper bound** — `models.py:24–30`  
   Hexadecimal identifiers longer than 40 characters are accepted.

3. **Regression coverage is incomplete** — `test_ledger.py`  
   The passing suite covers common workflows but misses the failure cases above, particularly reload behavior, nested rollback, ambiguous prefixes, and normalized protected paths.

---

**Verification:** Reviewed all five requested modules against the specification and test suite. Ran `python3 -B -m unittest -q test_ledger` successfully. No repository files were edited.

Verdict: NEEDS_REVISION
