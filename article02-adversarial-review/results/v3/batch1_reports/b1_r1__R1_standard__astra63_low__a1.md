Reviewed all five Python modules against `SPEC.md` and `test_ledger.py`. **The implementation is not ready to merge.**

All 20 existing tests pass, but several specification violations remain. I also reproduced four failure scenarios independently. No repository files were edited.

## Blockers

| Location | Issue |
|---|---|
| `index.py:17–30`, `ledger.py:395–407` | **Stale approvals authorize pushes.** Index rebuilding caches historical approvals without checking the active request. After reload, `check_push` can succeed while `check_merge` correctly rejects the same commit. Reproduced. |
| `ledger.py:55–57`, `policy.py:16–24` | **Protected-path policy bypass.** Protection is evaluated before path normalization. Paths such as `src/../auth/config.py` permit same-provider tier-1 approval. Reproduced. |
| `index.py:37–45` | **Ambiguous SHA prefixes silently resolve.** The resolver returns the first matching commit instead of raising `LedgerError`, potentially authorizing the wrong commit. |
| `storage.py:22–29`, `ledger.py:227–241` | **Batch rollback is not atomic.** Shallow snapshots share nested lists. A failed batch following an unverified-item resolution leaves memory partially mutated while disk remains unchanged. Reproduced. |
| `storage.py:32–38`, `policy.py:77`, `ledger.py:366` | **Chained amendments succeed after reload.** Persistence removes `_amend_depth`, causing the eligibility check to default to zero. Reproduced. |
| `ledger.py:227–241` | **Unverified resolution bypasses review lifecycle restrictions.** Missing active-request and escalation checks allow resolution of superseded or escalated reviews. Resolving a historical review can also populate the push approval cache. |

## Majors

| Location | Issue |
|---|---|
| `ledger.py:144–154` | **Single-reopen restriction is lost.** Recording `PendingUnverified` resets both `revision_rounds` and `reopen_pending`, granting additional rejection rounds contrary to §3. |
| `policy.py:9–13` | **Boolean tiers are accepted.** `isinstance(tier, int)` accepts `True` and `False`, silently interpreting them as tiers 1 and 0. The specification requires exact integers. |
| `models.py:50–63` | **Invalid unverified-item containers are accepted.** Bare strings are split into characters, and sets, dictionaries and generators are also accepted despite the list/tuple requirement. |
| `ledger.py:317–378` | **An approval can be reused for multiple amendments.** The source record's amendment count is never updated. Both A→B and A→C can succeed from the same original approval, violating the one-amend-per-approval rule. |
| `storage.py:32–38` | **Valid review IDs can disappear during persistence.** Recursive underscore-key removal also removes user-provided IDs such as `_review1`, leaving dangling active-request references after reload. |

## Minors

- **`models.py:24–30`** — SHA validation accepts hexadecimal strings longer than 40 characters.
- **`ledger.py:55–57`, `models.py:50–63`** — Malformed inputs can leak `AttributeError` or `TypeError` instead of the required `LedgerError`.
- **`ledger.py:395–407`** — `allow_tier0` accepts arbitrary truthy values, including `"false"`, which can unintentionally enable self-audit pushes.
- **`test_ledger.py`** — Regression coverage is missing for ambiguous prefixes, normalized protected paths, stale approvals after reload, nested rollback, amendment persistence, and the unverified reopen sequence.

The existing suite establishes a useful baseline, but it misses several failure paths that directly affect approval integrity and persistence. These should be fixed and covered by regression tests before merging.

Verdict: NEEDS_REVISION
