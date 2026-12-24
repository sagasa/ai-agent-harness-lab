I wrote the review below. All 20 tests in `test_ledger.py` pass, but they miss several spec violations. I confirmed five of them with a scratch script run on a temp copy, and found the rest by reading the code. No files were edited.

## Blockers

1. **Path tricks let a same-provider tier=1 review through on protected paths** (`policy.py:279-287`). `is_protected_change` works on the raw paths, not the normalized ones. It doesn't resolve `..` and doesn't strip a leading `./`. **Confirmed:** with `changed_paths=["docs/../security/x"]`, a same-provider tier=1 approval was accepted. `./auth/x` would get through the same way. The request already stores the normalized paths, so the check should use those.
2. **`tier=True` / `tier=False` are accepted** (`policy.py:274`). `isinstance(True, int)` is true in Python, so booleans pass as 1 and 0. **Confirmed:** `tier=True` was accepted.
3. **A chained amend is allowed after reloading from disk** (`storage.py:158-164`, `policy.py:340`). The amend count is saved as `_amend_depth`, and `_strip_transient` drops every key starting with `_` before writing. After a reload the count is 0, so a second amend goes through. **Confirmed:** spec §4.4 requires this to fail.
4. **After a reload, `check_push` can use an old, replaced approval** (`index.py:226-231`). `rebuild` caches any `Approved` record for a commit, whether or not it's still the active review. **Confirmed:** I created a new request on an approved commit. In memory, push was blocked; after reload it returned `(True, 'Push allowed by r2')`. This breaks §6 and makes the merge and push gates disagree: `check_merge` reads the state directly, while `check_push` reads the cache.
5. **An ambiguous short SHA doesn't raise** (`index.py:243-245`). `resolve_commit_sha` returns the first prefix match. **Confirmed:** with two commits starting `abcdef1`, `check_merge("abcdef1")` went ahead instead of raising `LedgerError`.
6. **Rollback is not really atomic** (`storage.py:148-155`). `clone_state` only copies one level deep. Nested lists like `history`, `required_unverified` and `resolved_unverified` are shared with the live state and changed in place (e.g. `rec["required_unverified"].remove(...)` at `ledger.py:576`, `cstate["history"].append`). If a batch resolves an item and then a later item fails, the "restored" state still shows the item as resolved. This violates §5. Found by reading the code, not run.
7. **`resolve_unverified` skips required checks** (`ledger.py:567-582`). It doesn't reject replaced/inactive `review_id`s or commits in `EscalationRequired`, which §6 requires.
8. **A `PendingUnverified` verdict undoes the reopen limit** (`ledger.py:491-493`). Any verdict other than `NeedsRevision` sets `revision_rounds = 0` and `reopen_pending = False`. That includes `PendingUnverified`, and also `Approved` with unresolved items. After `reopen_once`, recording an unverified approval and then replacing and rejecting it gives two fresh rejection rounds, which §3 explicitly forbids.

## Majors

1. **A bare string for `required_unverified` is split into characters** (`models.py:107-120`). `"abc"` becomes three items `a`, `b`, `c` instead of raising `LedgerError` (§6). `normalize_changed_paths` already guards against this; `normalize_unverified` doesn't.
2. **Amending onto a commit with an open request quietly takes it over** (`ledger.py:676-712`). The target's existing `Pending` request is never marked `Superseded`; its active pointer is just overwritten.

## Minors

- `amend` calls `_commit_entry(old_sha)` before taking the snapshot, so a failed amend can still leave a new entry in memory.
- `escalate` accepts a replaced or inactive `review_id`.
- Paths like `..` or `../x` normalize to something outside the repo and are accepted silently. They should probably be rejected.
- `record_review` updates the index before the save succeeds. Rollback rebuilds it, but that rebuild has the bug in Blocker 4.
- The tests need new cases for: path traversal, boolean tiers, chained amend after reload, ambiguous prefixes, batch rollback with nested changes, gates after reload with a replaced approval, and unverified approvals after `reopen_once`.

It isn't ready to merge: the eight blockers above break core spec requirements, five of them confirmed by running the code.

Verdict: NEEDS_REVISION
