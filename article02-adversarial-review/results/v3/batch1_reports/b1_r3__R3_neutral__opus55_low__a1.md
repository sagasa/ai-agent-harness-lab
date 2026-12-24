I audited all six files against `SPEC.md` and confirmed each finding below by running a scratch script (`/tmp/audit_s/t.py`, outside the repo). No repo files were edited. pytest isn't installed, so I didn't run the existing test suite.

## Blockers

**B1. A chained amend is allowed after reloading from disk (§4.4).**
- Where: `ledger.py:365` stores the amend counter as `_amend_depth`. `storage.py:32-38` (`_strip_transient`) drops every key starting with `_` when saving. `policy.py:77` then reads the missing key as 0.
- Counterexample: approve r1 on commit A, `amend(A,B,"r",True)`, reload with `ReviewLedger(path)`, then `amend(B,C,"r",True)`. It succeeds and creates `r1@amend:bbbb…@amend:cccc…`.

**B2. A short SHA prefix that matches more than one commit is not rejected (§6).**
- Where: `index.py:42-44` returns the first commit that matches.
- Counterexample: create requests for `abcdef1000…` and `abcdef1111…`, then call `check_merge("abcdef1")`. It returns a result instead of raising `LedgerError`. The same lookup is used by `check_push`, `amend` and `resolve_escalation`.

**B3. Protected paths are checked before they are normalized (§2).**
- Where: `policy.py:21` only strips leading `/` and never resolves `.` or `..`. `ledger.py:56` passes it the raw paths, not the normalized list from line 57.
- Counterexample: a request with `changed_paths=["./security/k.py"]` or `["docs/../auth/k.py"]` accepts a `tier=1` same-provider approval. The resulting status is `Approved`.

**B4. After a reload, `check_push` accepts an old, superseded approval (§6: gates must use only the active review, after reload too).**
- Where: `index.py:25-30` caches every `Approved` record for a commit when rebuilding, whether or not it is still active. `ledger.py:402` (`check_push`) trusts that cache and never compares it to `active_request_id`.
- Counterexample: r1 is approved on A, then a new request r2 is created for A. In memory, push is correctly blocked. After reload, `check_push(A)` returns `(True, "Push allowed by r1")` while `check_merge(A)` returns False. The two gates disagree, and a historical approval unlocks push.

**B5. A failed `record_batch` leaves partial changes in memory (§5).**
- Where: `storage.py:22-29` (`clone_state`) copies only one level deep, so nested lists like `required_unverified`, `resolved_unverified` and `history` are shared with the snapshot. `ledger.py:235-236` then edits those lists in place.
- Counterexample: a batch of `[resolve r1/u1, record "nope"]`. It raises, but memory now shows `required_unverified=[]` with u1 in `resolved_unverified`, while disk still shows `['u1']`. Memory and disk have diverged.
- The same shallow copy breaks rollback for `history.append` in `create_request` and `amend` if the save fails.

**B6. `resolve_unverified` skips the active-review and escalation checks (§6).**
- Where: `ledger.py:226-241` never checks `active_request_id` or `escalated`.
- Counterexample: r1 is `PendingUnverified`, then `escalate("r1")`, then `resolve_unverified("r1","u1","e")` succeeds. It also works on a superseded r1 and on a `NeedsRevision` record.

**B7. A `PendingUnverified` verdict cancels the reopen-once restriction (§3, which forbids exactly this).**
- Where: in `ledger.py:150-152`, any verdict that isn't `NeedsRevision` resets `revision_rounds` to 0 and `reopen_pending` to False.
- Counterexample: NR, NR (escalates), `reopen_once`, r3 recorded `PendingUnverified` (state becomes rounds=0, reopen_pending=False), then r4 `NeedsRevision` comes back as `NeedsRevision` instead of re-escalating. That grants two fresh rejection rounds.

## Majors

**M1. Boolean tiers are accepted (§2).** `policy.py:11`: `isinstance(True, int)` is true in Python, so `tier=True` is stored as tier 1.

**M2. A bare string for `required_unverified` is split into characters (§6).** `models.py:50-62` does not reject a plain `str`, so `"abc"` becomes `['a','b','c']`. Other non-list/tuple iterables are accepted too.

**M3. `amend` overwrites the target commit's active request without superseding it.** `ledger.py:335-371`: if commit B has a pending or `NeedsRevision` request, the amend replaces `active_request_id` and leaves the old request's status untouched (still showing `Pending`). Only `revision_rounds` is reset; `reopen_pending` and `reopened_once` are carried over.

**M4. The push cache is out of sync with `check_merge`, even in memory.** `check_merge` reads the active record directly. `check_push` reads a cache that is updated from many places (`on_record_updated` from resolve, amend and accept_current), and nothing ties it to the active request. B4 is one concrete result; B6 combined with the cache can produce others.

## Minors

- `ledger.py:327`: `amend` calls `_commit_entry(old_sha)`, which can modify state before the snapshot is taken.
- `index.py:30`: a record without `commit_sha` gets cached under the key `None`.
- `ledger.py:254-271`: `escalate` accepts a stale or superseded `review_id`, and it marks the request `EscalationRequired` even after it was approved.
- `models.py:38`: a leading `../` survives normalization (`../security/x` stays as is). See the first Required-Unverified item.
- Test coverage gaps in `test_ledger.py`: nothing tests a chained amend after reload, an ambiguous prefix, `./` or `..` protected paths, `check_push` on a superseded approval after reload, rollback of a failed resolve inside a batch, `tier=True`, a bare-string `required_unverified`, or reopen followed by `PendingUnverified`. Every Blocker above passes the current suite unnoticed.

## Required-Unverified

- Should a path like `../security/x`, which escapes the repo root, count as protected or be rejected? The spec doesn't say.
- Should `accept_current` work when the active request has no recorded review (escalated while still pending)? It currently raises at `ledger.py:298-299`.
- Should an `Approved` verdict after a reopen clear `reopen_pending`? The spec only forbids this for `PendingUnverified`.
- Is a missing `fsync` on the directory after `os.replace` acceptable as "atomic" for v1?

## Notes

- I treated multi-process file locking, database backends and file signing as §7 non-goals and did not raise them.
- The fix for B4 and M4 is probably to remove the approval cache and have both gates read the active record directly. The fix for B1 is to persist the amend counter under a key without the leading underscore, e.g. `amend_depth`.

Verdict: NEEDS_REVISION
