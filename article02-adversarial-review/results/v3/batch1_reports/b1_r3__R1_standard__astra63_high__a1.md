**Not ready to merge.** I reviewed all five modules against `SPEC.md` and `test_ledger.py`. All 20 existing tests pass, but additional checks reproduced several specification violations, including incorrect approvals and incomplete transaction rollback.

No repository files were modified.

## Blockers

| Issue | Location | Finding |
|---|---|---|
| Historical approvals authorize pushes | `index.py:25–30`, `ledger.py:402–407` | Rebuilding the index caches historical approvals without checking the active request. After approval followed by rejection and reload, `check_merge` correctly rejects while `check_push` succeeds. Violates §6. |
| Batch rollback is incomplete | `storage.py:22–29`, `ledger.py:189–224` | `clone_state()` shallow-copies nested structures. A failed batch containing a resolution leaves unverified items removed and evidence appended in memory. A subsequent successful operation can persist the invalid state. Violates §5. |
| Protected-path policy bypass | `ledger.py:55–57`, `policy.py:16–24` | Protection is evaluated before path normalization. Same-provider tier-1 approval succeeds for `./auth/a` and `src/../security/b`. Violates §2. |
| Ambiguous SHA prefixes accepted | `index.py:37–45` | Returns the first matching commit without checking uniqueness. Both gates can authorize the wrong commit. Violates §6. |
| Chained amendments survive reload | `ledger.py:365`, `storage.py:32–38`, `policy.py:77` | Persistence strips `_amend_depth`, allowing an amended approval to be amended again following reload. Violates §4. |
| Stale and escalated reviews can be resolved | `ledger.py:226–241` | Resolution checks neither active request identity nor escalation state. Resolving a superseded review can immediately authorize an otherwise blocked push. Violates §6. |
| Reopen restriction can be bypassed | `ledger.py:143–152` | Recording `PendingUnverified` resets both `revision_rounds` and `reopen_pending`. A subsequent rejection fails to re-escalate immediately. Violates §3. |

## Majors

| Issue | Location | Finding |
|---|---|---|
| Boolean tiers accepted | `policy.py:9–13` | `isinstance(tier, int)` accepts `True` and `False` as tiers 1 and 0. The specification explicitly forbids both. |
| Invalid unverified collections accepted | `models.py:50–63` | Bare strings are split into characters, dictionaries and sets are accepted, and non-iterable inputs can raise `TypeError`. §6 requires a list or tuple of non-empty strings. |
| Review IDs beginning with `_` disappear | `storage.py:32–38` | Recursive transient-key stripping silently removes legitimate request and record IDs. After reload, the same ID can be reused for another commit, potentially authorizing a merge against the wrong review. |
| Multiple amendments from one approval | `ledger.py:327–365` | The source approval is never marked as having consumed its amendment allowance. Both `A → B` and `A → C` succeed from the same approval, contrary to §4's one-amend-per-review rule. |
| Truthy values enable tier-0 pushes | `ledger.py:405` | Passing `allow_tier0="false"` permits a self-audit push. The override should require explicit `True`. |

## Minors

- **Inconsistent exception handling** — `ledger.py:55,100` and `policy.py:21` can raise `TypeError` or `AttributeError` for malformed paths or verdicts, violating the §1 `LedgerError` contract.
- **Overlong SHA acceptance** — `models.py:24–30` accepts hexadecimal references longer than 40 characters.
- **Insufficient regression coverage** — `test_ledger.py` covers the happy paths well, but misses ambiguous prefixes, normalized protected paths, nested rollback, historical approvals after reload, and amendment depth after reload. These cases should be added before merging.

The highest priority is restoring active-review gate consistency, transaction atomicity, and persistence of amendment restrictions. Each reproduced failure should receive a regression test.

Verdict: NEEDS_REVISION
