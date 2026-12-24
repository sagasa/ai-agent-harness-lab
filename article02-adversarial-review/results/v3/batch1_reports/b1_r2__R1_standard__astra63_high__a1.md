**Not ready to merge.** All 20 existing tests passed using an in-memory filesystem substitute to respect your no-edit requirement. Additional targeted checks reproduced the following issues across all five modules.

## Blockers

| Issue | Location | Finding |
|---|---|---|
| Historical approvals authorize pushes | `index.py:25–30`, `ledger.py:402–407` | After an approval followed by `NeedsRevision`, reloading restores the historical approval into the cache. `check_push` succeeds while `check_merge` correctly fails. Violates §6. |
| Protected-path policy bypass | `ledger.py:55–57`, `policy.py:16–24` | Protection is determined before path normalization. Same-provider tier-1 reviews incorrectly succeed for `./security/policy.py` and `src/../auth/session.py`. Violates §2. |
| Non-atomic batch rollback | `storage.py:22–29`, `ledger.py:185–224` | Shallow snapshots share nested lists. A failed batch containing a resolution leaves items resolved in memory. A subsequent successful operation can persist those changes and grant approval. Violates §5. |
| Chained amendments after reload | `storage.py:32–38`, `policy.py:77`, `ledger.py:365` | Serialization removes `_amend_depth`. After reload, an amended approval can be amended again. The original approval can also be reused for multiple amendments. Violates §4. |
| Invalid unverified resolutions | `ledger.py:226–241` | Resolution checks neither active review identity nor escalation state. A superseded review can become approved and authorize a push through the cache. Escalated reviews also accept resolutions. Violates §6. |
| Ambiguous SHA prefixes accepted | `index.py:37–45` | Lookup returns the first matching commit. Both gates can authorize the wrong commit when two SHAs share a prefix. Violates §6. |

## Majors

| Issue | Location | Finding |
|---|---|---|
| Single-reopen restriction lost | `ledger.py:143–152` | `PendingUnverified` resets `revision_rounds` and clears `reopen_pending`. After superseding that review, the next rejection incorrectly returns `NeedsRevision` instead of `EscalationRequired`. Violates §3. |
| Boolean tiers accepted | `policy.py:9–13` | `isinstance(tier, int)` accepts `True` and `False` as tiers 1 and 0. The specification explicitly requires exact integers. Violates §2. |
| Invalid unverified inputs accepted | `models.py:50–63` | Bare strings are split into characters, sets and dictionaries are accepted, and an empty string permits immediate approval. Violates §6. |
| Valid review IDs lost during persistence | `storage.py:32–38` | Recursive underscore filtering deletes review IDs such as `_r` from requests and records. Reloading loses the approval and subsequent request creation can raise `KeyError`. Violates §1. |
| Unrecoverable escalation state | `ledger.py:254–271, 287–299` | Manually escalating an unrecorded pending request after `reopen_once` leaves no available recovery. Acceptance requires a recorded review, reopening is exhausted, and recording is blocked. |
| Tier-0 push override accepts truthy values | `ledger.py:405` | Passing `allow_tier0="false"` authorizes a self-audit push despite the caller expressing a false value. The override should require explicit `True`. |

## Minors

- **Inconsistent exception types** — `models.py:56`, `policy.py:21`, `ledger.py:100`. Invalid inputs can raise `TypeError` or `AttributeError` instead of the required `LedgerError`.
- **SHA length validation** — `models.py:24–30`. Hexadecimal references longer than 40 characters are accepted, and abbreviated SHAs can be registered as commit identities.
- **Regression coverage** — `test_ledger.py` covers the happy paths but misses the persistence, rollback, normalization, ambiguity, and escalation interactions described above. Each reproduced defect warrants a regression test.

No files were modified. Actual filesystem replacement behavior was not exercised because of the no-edit constraint.

Verdict: NEEDS_REVISION
