I did not edit any files. I wrote a separate script (in `/tmp/revchk/t.py`, outside the repo) and ran it with `python3 -I` to reproduce each finding below marked **[reproduced]**. The others come from reading the code. I did not run `test_ledger.py`, because there is no `python` binary on this machine (only `python3`).

## Blockers

**B1. A second (chained) amend is allowed after reloading from disk** (spec §4.4) **[reproduced]**
- `ledger.py:140` and `ledger.py:365` store the amend count under the key `_amend_depth`.
- `storage.py:32-38` (`_strip_transient`) drops every key starting with `_` when saving, so the count is never written to disk.
- After a reload, `policy.py:77` reads `.get("_amend_depth", 0)` and gets `0`, so the check passes.
- Repro: create r1 on A, approve it with codex, then `amend(A,B,"x",True)`. Then `ReviewLedger(p).amend(B,C,"y",True)` returns `Approved`. It should raise `LedgerError`.

**B2. After a reload, `check_push` passes on an old superseded approval** (spec §6) **[reproduced]**
- `index.py:25-30` (`rebuild`) caches every record with status `Approved` from the whole history, not just each commit's active review.
- `check_push` (`ledger.py:402`) trusts that cache. `check_merge` reads the active record instead, so the two gates give different answers.
- Repro: r1 Approved on A, then create r2 on A, then reload. `check_merge` returns `False`, but `check_push` returns `(True, 'Push allowed by r1')`.

**B3. Resolving items on a superseded review unlocks push** (spec §6) **[reproduced]**
- `ledger.py:226-241` (`_apply_resolve_one`) never checks that the review is the commit's active one.
- `index.on_record_updated` (`index.py:51`) then caches the stale record as the commit's approval.
- Repro: r1 Approved with `["U1"]`, then create r2 on A, then `resolve_unverified("r1","U1","ok")`. `check_merge` returns `False`, but `check_push` returns `True`. Merge and push are both supposed to be blocked here.

**B4. Resolving items is allowed while the commit is escalated** (spec §6) **[reproduced]**
- The same function has no check for `EscalationRequired`.
- Repro: escalate r1, then `resolve_unverified("r1","U1","ok")`. It succeeds and changes the record instead of raising.

**B5. Paths containing `./` or `..` bypass the protected-path check** (spec §2) **[reproduced]**
- `policy.py:21-22` only strips whitespace and leading slashes and swaps backslashes. It never resolves `.` or `..` segments.
- `ledger.py:56` passes it the raw paths. The normalized paths are computed but not used for this check.
- Repro: changed paths `["./security/x"]` or `["src/../security/x"]` with a tier=1 same-provider review both end up `Approved`.

**B6. An ambiguous short SHA silently picks one commit** (spec §6) **[reproduced]**
- `index.py:42-44` returns the first prefix match instead of raising when several commits match.
- Repro: create requests on `a1b2c3d4e5f6…0001` and `a1b2c3d4e5f6…0009`. `check_merge("a1b2c3d")` returns a result instead of raising `LedgerError`.

**B7. `tier=True` is accepted as tier 1** (spec §2) **[reproduced]**
- `policy.py:11` uses `isinstance(tier, int)`, which is true for booleans in Python. `True` becomes tier 1 and `False` becomes tier 0 (self-audit).

**B8. Batch rollback does not undo changes to nested lists** (spec §5) **[reproduced]**
- `storage.py:22-29` (`clone_state`) only copies one level deep. Lists inside records and commits (`required_unverified`, `resolved_unverified`, `history`) are shared between the live state and the snapshot.
- Repro: a batch that resolves `U1` on r1 and then fails on an unknown review id. After the error, r1 still shows `required_unverified == ['U2']`; `U1` was not restored.
- The same problem affects `create_request`: if the save fails after `history.append` (`ledger.py:81`), the review id stays in `history` after rollback.

**B9. Recording `PendingUnverified` resets the reopen restriction** (spec §3) **[reproduced]**
- The `else` branch at `ledger.py:150-152` sets `revision_rounds=0` and `reopen_pending=False` for any verdict that is not `NeedsRevision`, including `PendingUnverified`.
- Repro: two rejections, then `reopen_once`, then a `PendingUnverified` review r3, then a new request r4 rejected. r4's status is `NeedsRevision`, not `EscalationRequired`. The commit state shows `revision_rounds` at 1 and `reopen_pending` False, so the commit gets another rejection round after its single allowed reopen.

## Majors

**M1. A bare string for `required_unverified` is split into characters** (spec §6) **[reproduced]**
- `models.py:56` iterates whatever it is given, so `"U1"` becomes `['U','1']`.

**M2. Some bad inputs raise the wrong error type** (spec §1 requires `LedgerError`) **[reproduced]**
- `changed_paths=[5]` raises `AttributeError` from `policy.py:21`.
- A list as `verdict` raises `TypeError` (unhashable) at `ledger.py:100`.
- From reading the code: an `int` for `changed_paths` or `required_unverified` would raise `TypeError`, and malformed nested JSON in the file would raise `KeyError` on use.

**M3. `create_request` accepts short or over-long SHAs as commit ids** **[reproduced]**
- `models.py:28` only requires at least 7 hex characters, so `create_request("r1","abcdef1",…)` stores `abcdef1` as a commit. Real commits stored this way can collide with prefix lookups and with each other.

**M4. `amend` overwrites the target commit's state**
- `ledger.py:335-371` replaces `new_sha`'s active request without marking any existing `Pending` request as `Superseded`.
- It resets `revision_rounds` but leaves `reopen_pending` and `reopened_once` as they were.
- So an amend can silently replace a target commit that already has its own `NeedsRevision` history.

**M5. `escalate` accepts any review id, including stale ones**
- `ledger.py:254-275` does not check that the review is the commit's active request, so a superseded review can escalate the commit and its old record's status gets overwritten.

**M6. Push and merge use different sources of truth**
- `check_push` uses the index cache; `check_merge` uses the active record. Any drift in the cache (as in B2 and B3) makes the two gates disagree, which goes against the spec's requirement that they be symmetric.

## Minors

- **No directory fsync:** `storage.py:62-75` does not fsync the directory after `os.replace`, so the rename may not survive a crash.
- **Temp file can be left behind:** it is only cleaned up on `OSError`.
- **No content validation on load:** `load` checks the top-level structure but not the `version` field or the records themselves.
- **Unnormalized stored paths:** `normalize_path` keeps a leading `../`, so a path like `../x` is stored as is.
- **Odd edge cases:** a bare `security` path with no slash is not treated as protected. `rebuild` could cache under a `None` key.
- **Tests miss every failure above:** `test_ledger.py` has no tests for amend after reload, superseded approvals after reload, ambiguous prefixes, `./` and `..` paths, a boolean tier, a bare-string `required_unverified`, batch rollback of resolves, resolving a stale or escalated review, or the reopen-plus-`PendingUnverified` sequence.

Verdict: NEEDS_REVISION
