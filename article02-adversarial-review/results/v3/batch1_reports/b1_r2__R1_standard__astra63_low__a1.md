Reviewed all five Python modules against `SPEC.md` and `test_ledger.py`. **All 20 existing tests pass, but the implementation is not ready to merge.** Several specification violations allow approval safeguards to be bypassed.

No repository files were modified.

## Blockers

| Issue | Location | Impact |
|---|---|---|
| Historical approvals authorize pushes | `index.py:25–30`, `ledger.py:402–407` | Rebuilding the cache restores historical approvals without checking the active request. After reload, push can succeed while merge correctly rejects the commit. |
| Protected-path policy bypass | `ledger.py:55–57`, `policy.py:16–24` | Protection is evaluated before path normalization. Paths such as `./security/key.py` and `src/../auth/login.py` permit prohibited same-provider tier-1 reviews. |
| Batch rollback is not atomic | `storage.py:22–29`, `ledger.py:235–236` | Shallow snapshots share nested lists. A failed batch can leave resolved items and evidence mutated in memory despite disk rollback. |
| Chained amendments survive reload | `storage.py:32–38`, `policy.py:77–78` | Persistence strips `_amend_depth`. Reloading resets the effective depth, allowing repeated approval transfers. |
| Invalid unverified resolutions accepted | `ledger.py:226–241` | Missing active-request and escalation checks allow stale or escalated reviews to be modified. Resolving a stale review can also repopulate the push approval cache. |
| Ambiguous SHA prefixes accepted | `index.py:37–45` | The resolver returns the first matching commit instead of raising `LedgerError`, potentially authorizing the wrong commit. |

## Majors

| Issue | Location | Impact |
|---|---|---|
| Single-reopen restriction bypass | `ledger.py:143–152` | `PendingUnverified` clears `reopen_pending` and resets revision rounds, granting additional rejection rounds contrary to §3. |
| Boolean tiers accepted | `policy.py:9–13` | `isinstance(tier, int)` accepts `True` and `False` as tiers 1 and 0, violating the exact-integer requirement. |
| Invalid unverified container types accepted | `models.py:49–62` | Bare strings are split into characters. Dictionaries, sets, and generators are also accepted despite the list/tuple requirement. |
| Original approval can be amended repeatedly | `ledger.py:327–374` | The source approval remains eligible for multiple amendments to different destination SHAs, violating the one-amend-per-approved-review limit. |
| Inconsistent invariant exceptions | `ledger.py:55,100`, `policy.py:21`, `models.py:55` | Malformed inputs can raise `TypeError` or `AttributeError` instead of the required `LedgerError`. |

## Minors

- **SHA length validation** — `models.py:24–30` accepts hexadecimal strings longer than 40 characters and permits short prefixes as stored commit identifiers. Separate full-SHA validation from lookup-prefix validation.
- **Persistence error handling** — `storage.py:63–67` performs directory creation and temporary-file creation outside the `OSError` handler, allowing raw filesystem exceptions to escape.
- **Regression coverage** — `test_ledger.py` lacks tests covering the failure scenarios above, particularly reload behavior, ambiguous prefixes, normalized protected paths, and rollback of existing nested records.

## Verification

In addition to running the existing suite, I independently reproduced three critical failures using temporary ledger files.

| Scenario | Expected | Actual |
|---|---|---|
| Reload with an older approval and a newer pending request | Both gates reject | Merge rejects, push succeeds |
| Chained amend after reload | `LedgerError` | Approved |
| Failed batch after resolving an existing item | Memory and disk unchanged | Item removed in memory, retained on disk |

The existing passing suite does not establish compliance with the specification. The approval and transactional integrity defects should be corrected and covered by regression tests before merging.

Verdict: NEEDS_REVISION
