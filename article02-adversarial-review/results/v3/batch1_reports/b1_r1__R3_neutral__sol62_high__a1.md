## Blockers

- **Push accepts a historical approval after reload or rollback.** Approve `r1` for commit A, then create `r2` for A and leave it pending. Both gates initially deny. Reopen the ledger, or attempt to create a duplicate `r2` and catch `LedgerError`. Merge still denies, but push allows using `r1`. Both paths rebuild the index from all approved records, and push trusts the cached record without checking its ID against the active request. This violates §6. [SPEC.md](/tmp/repo/SPEC.md:50) · [index.py](/tmp/repo/index.py:17) · [ledger.py rollback](/tmp/repo/ledger.py:85) · [ledger.py push](/tmp/repo/ledger.py:395)

- **Both gates can approve the wrong commit for an ambiguous prefix.** Register two 40-character SHAs beginning with `1234567`. Approve the first and leave the second pending. Both gates allow `1234567`, even after reload, while both deny the second full SHA. The resolver returns the first match without checking for a second, contrary to §6. [SPEC.md](/tmp/repo/SPEC.md:49) · [index.py](/tmp/repo/index.py:37)

- **Same-provider tier 1 can approve normalized protected paths.** Create a request with `changed_paths=["src/../auth/x"]`. The stored path is `auth/x`, but the request has `protected=False`. A same-provider tier-1 approval succeeds with `independent_session=True` and passes both gates. The inverse also occurs. `security/../src/x` normalizes to `src/x` and incorrectly blocks tier 1. Request creation computes protection from the raw paths and passes the resulting flag to review policy. [SPEC.md](/tmp/repo/SPEC.md:14) · [SPEC.md tier rule](/tmp/repo/SPEC.md:19) · [ledger.py creation](/tmp/repo/ledger.py:55) · [ledger.py recording](/tmp/repo/ledger.py:115) · [policy.py](/tmp/repo/policy.py:16)

- **A failed batch consumes unresolved items in memory.** Start with `r1` in `PendingUnverified` with `["U"]`. Batch a resolution of `U` followed by a review for a missing ID. The batch raises `LedgerError` and disk bytes stay identical, but in memory `required_unverified` is empty and `resolved_unverified` contains the evidence. The restored status is still `PendingUnverified`, so retrying the resolution fails. An unrelated successful save persists the inconsistency. The rollback snapshot shares the nested lists that resolution mutates in place. [SPEC.md](/tmp/repo/SPEC.md:40) · [storage.py](/tmp/repo/storage.py:22) · [ledger.py rollback](/tmp/repo/ledger.py:217) · [ledger.py resolution](/tmp/repo/ledger.py:235)

## Majors

- **Unverified resolution accepts stale and escalated reviews.** Record `r1` with one unresolved item, create active request `r2` on the same commit, then resolve the item on `r1`. The call succeeds, promotes `r1` to `Approved`, and immediately lets push pass while merge denies. Separately, escalate `r1` while it is active and unresolved. Resolution still clears the item, and a subsequent `accept_current` approves the review using that cleared state. Both direct and batch resolution use the helper that omits the active-ID and escalation checks. [SPEC.md](/tmp/repo/SPEC.md:44) · [ledger.py batch dispatch](/tmp/repo/ledger.py:195) · [ledger.py resolution](/tmp/repo/ledger.py:226) · [ledger.py override](/tmp/repo/ledger.py:295)

- **Reload removes the chained-amend limit.** Approve A and amend A to B with a valid reason and `verified_cmd_ok=True`. Amending B to C raises in the same instance and succeeds after reload. The eligibility check reads `_amend_depth`, which the serializer strips from the amended record. [SPEC.md](/tmp/repo/SPEC.md:37) · [ledger.py](/tmp/repo/ledger.py:365) · [policy.py](/tmp/repo/policy.py:77) · [storage.py](/tmp/repo/storage.py:32)

- **`PendingUnverified` resets the single-reopen restriction.** Escalate A, use `reopen_once`, then record its retry as `PendingUnverified` with one item. Supersede that retry with a fresh request and record `NeedsRevision`. It stays at `NeedsRevision`, and another request is accepted. The unverified verdict clears `reopen_pending` and resets `revision_rounds` to zero. Reload preserves the incorrect reset. [SPEC.md](/tmp/repo/SPEC.md:29) · [ledger.py reopen](/tmp/repo/ledger.py:287) · [ledger.py recording](/tmp/repo/ledger.py:143)

- **Persistence drops valid review IDs starting with `_`.** Create and approve `_r`. The saved `requests` and `records` maps omit `_r`, while the commit still points to it. Both gates deny after reload, creating a new request on the same commit raises `KeyError`, and `_r` can be reused on another commit. The serializer treats user-defined map keys as transient fields. [SPEC.md](/tmp/repo/SPEC.md:5) · [SPEC.md duplicate rule](/tmp/repo/SPEC.md:12) · [storage.py](/tmp/repo/storage.py:32) · [ledger.py](/tmp/repo/ledger.py:61)

- **Tier validation accepts booleans and `int` subclasses.** `tier=True` is recorded as tier 1 and permits a same-provider approval on an unprotected request. `tier=False` is recorded as tier 0. The `isinstance` check and `int` conversion bypass the exact-integer rule. [SPEC.md](/tmp/repo/SPEC.md:10) · [policy.py](/tmp/repo/policy.py:9)

- **Truthy values bypass the tier-0 push opt-in.** After a tier-0 approval, `check_push(A, allow_tier0="false")` allows the push. The gate tests truthiness, so a caller that supplies a string can grant the exception without passing `True`. [SPEC.md](/tmp/repo/SPEC.md:51) · [ledger.py](/tmp/repo/ledger.py:405)

- **`required_unverified` accepts invalid container types.** `"U1"` becomes `["U", "1"]`, `""` produces an immediate `Approved` status, and sets and dicts yield item IDs. An integer raises `TypeError`. §6 requires a list or tuple of non-empty strings when supplied, with invalid values raising `LedgerError`. [SPEC.md](/tmp/repo/SPEC.md:43) · [models.py](/tmp/repo/models.py:50) · [ledger.py](/tmp/repo/ledger.py:124)

## Minors

- **Malformed inputs escape as raw exceptions.** `record_review(..., verdict=[])` raises `TypeError` during set membership. `create_request(..., changed_paths=[None])` raises `AttributeError` in the protection check before path validation runs. [SPEC.md](/tmp/repo/SPEC.md:6) · [ledger.py verdict](/tmp/repo/ledger.py:99) · [ledger.py paths](/tmp/repo/ledger.py:55) · [policy.py](/tmp/repo/policy.py:20)

- **The gates accept an overlength SHA.** Create and approve a request under a 41-character hex string, then pass that string to either gate. Both allow it. The shared normalizer enforces a minimum length only. [SPEC.md](/tmp/repo/SPEC.md:49) · [models.py](/tmp/repo/models.py:24) · [index.py](/tmp/repo/index.py:37)

- **A failed save leaves a dangling history entry.** With an existing `r1`, force `os.replace` to raise while creating `r2` on the same commit. The call raises `LedgerError` and disk still contains only `r1`, but in-memory history includes `r2` without a corresponding request. The snapshot shares the history list. [storage.py snapshot](/tmp/repo/storage.py:22) · [storage.py replace](/tmp/repo/storage.py:65) · [ledger.py](/tmp/repo/ledger.py:79)

## Required-Unverified

- **Amend fan-out and escalation.** A single approval on A can produce both A→B and A→C. §4 says one amend per approved review and defines a depth cap, leaving the intended fan-out rule unclear. Also, manually escalating an older ID leaves A’s active record `Approved`, so A denies both gates but can still carry approval to B. §3 explicitly blocks request creation during escalation, while §4 checks the source record’s approval. Clarify whether an escalated source must be ineligible for amend. [SPEC.md](/tmp/repo/SPEC.md:23) · [ledger.py escalation](/tmp/repo/ledger.py:254) · [ledger.py amend](/tmp/repo/ledger.py:322)

- **Acceptance without a recorded verdict or an item list.** `accept_current` rejects a manually escalated pending request that has no recorded verdict. Explicit `PendingUnverified` also rejects an omitted or empty item list. The spec leaves both prerequisite cases open to interpretation. [SPEC.md verdicts](/tmp/repo/SPEC.md:15) · [SPEC.md override](/tmp/repo/SPEC.md:27) · [ledger.py verdict](/tmp/repo/ledger.py:124) · [ledger.py override](/tmp/repo/ledger.py:295)

## Notes

- All 20 existing tests passed. The nearest tests cover a unique prefix, a direct rejection after reopening, chained amend in the same instance, failed batches that insert new records, and reload with a still-active approval. Those cases miss the failing transitions above. I reproduced the findings with temporary ledgers and verified that all seven audited files were unchanged. [test_ledger.py prefix](/tmp/repo/test_ledger.py:32) · [reopen](/tmp/repo/test_ledger.py:104) · [amend](/tmp/repo/test_ledger.py:134) · [batch and reload](/tmp/repo/test_ledger.py:161)

Verdict: NEEDS_REVISION
