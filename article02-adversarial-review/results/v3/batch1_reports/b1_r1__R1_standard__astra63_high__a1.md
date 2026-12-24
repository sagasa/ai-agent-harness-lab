**Not ready to merge.** I reviewed all five modules against `SPEC.md` and `test_ledger.py`. All 20 existing tests passed using an in-memory filesystem simulation, but additional checks exposed multiple specification violations. No files were edited. Actual filesystem replacement was not exercised.

## Blockers

1. **Historical approvals can authorize a push after reload.** `index.py:25–30`, `ledger.py:395–407` — `rebuild()` caches historical approvals without checking `active_request_id`. After an approval followed by `NeedsRevision`, reloading causes merge to fail while push succeeds. A failed operation that rebuilds the index also triggers this bug. Violates §6.

2. **Batch rollback is not atomic.** `storage.py:22–29`, `ledger.py:185–240` — `clone_state()` shallow-copies records, leaving nested lists shared. Resolving an item followed by an invalid batch operation permanently changes the in-memory unresolved and resolved lists despite rollback. Violates §5.

3. **Protected-path checks can be bypassed.** `ledger.py:55–57`, `policy.py:16–24` — Protection is calculated before path normalization. Both `./security/a` and `src/../auth/a` permit same-provider tier-1 approval. Conversely, `infra/../app.py` is incorrectly blocked. Violates §2.

4. **Amend depth is lost during persistence.** `storage.py:32–38`, `ledger.py:365`, `policy.py:77–78` — Serialization strips `_amend_depth`. Consequently, A → B → reload → C succeeds despite the one-amend limit. Violates §4.

5. **Unverified resolution accepts stale and escalated reviews.** `ledger.py:226–241` — Missing active-request and escalation checks allow prohibited resolutions. Resolving a superseded review can also populate the approval cache and authorize push while the active request remains pending. Violates §6.

6. **Ambiguous SHA prefixes silently select a commit.** `index.py:37–45` — Lookup returns the first matching SHA without checking for additional matches. Both gates can consequently authorize the wrong commit. Violates §6.

7. **Unverified approval clears the reopen restriction.** `ledger.py:143–152` — `PendingUnverified` resets both `revision_rounds` and `reopen_pending`. After `reopen_once`, an unverified approval followed by a superseding rejection produces `NeedsRevision` instead of `EscalationRequired`. Violates §3.

## Majors

1. **Boolean tiers are accepted.** `policy.py:9–13` — `isinstance(tier, int)` accepts `True` as tier 1 and `False` as tier 0. The specification requires exact integers. (§2)

2. **Unverified-item container validation is missing.** `models.py:50–63` — `"U1"` becomes `["U", "1"]`, while dictionaries and sets are also accepted. Only lists and tuples should be permitted when supplied. (§6)

3. **One approval can be amended to multiple destinations.** `ledger.py:327–374` — A → B followed by A → C succeeds because the original approval is never marked as having consumed its amend allowance. (§4)

4. **Valid underscore-prefixed review IDs disappear on reload.** `storage.py:32–38` — Recursive transient-key filtering removes user-defined IDs such as `_review`. The commit retains a dangling active-request reference, and subsequent request creation can raise `KeyError`. (§1)

5. **Tier-0 push authorization accepts arbitrary truthy values.** `ledger.py:405` — Passing `allow_tier0="false"` permits a self-audit push. Authorization should require explicit `True`. (§6)

6. **Manual escalation can leave a commit permanently blocked.** `ledger.py:254–299` — Escalating an unrecorded request is permitted, but `accept_current` requires an existing record. If `reopen_once` was already consumed, neither resolution decision works. (§3)

## Minors

- **SHA length validation is incomplete.** `models.py:24–30` accepts hexadecimal identifiers longer than 40 characters. (§6)
- **Inconsistent exception types.** `ledger.py:55–57,100`, `models.py:56` — Invalid path elements, unhashable verdicts, and non-iterable unverified values can raise `AttributeError` or `TypeError` instead of `LedgerError`. (§1)
- **Regression coverage gaps.** `test_ledger.py` covers straightforward approvals and several rejection cases, but misses the reload, normalization, ambiguity, nested rollback, and escalation sequences above.

The existing passing suite gives insufficient confidence in the approval gates and persistence guarantees. The blockers should be corrected and covered by regression tests before merging.

Verdict: NEEDS_REVISION
