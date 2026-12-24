**Not ready to merge.** All 20 tests in `test_ledger.py` pass, but they only cover the happy paths. I wrote scripts that reproduce each issue below; they're in `/tmp/rv_scripts/repro.py`, outside the repo. Every Blocker was confirmed by running it. No repo files were changed.

## Blockers

1. **`check_push` reads a stale approval cache, so a superseded approval can allow a push.** `check_merge` reads the actual active review, but `check_push` uses `CommitIndex._approved_cache` (`ledger.py:402`). `CommitIndex.rebuild()` (`index.py:24-29`) adds *every* `Approved` record to the cache, not just the active one. `rebuild()` runs on every reload and on every failed operation, so the cache goes wrong in both cases:
   - **After reload:** r1 is Approved, then r2 on the same commit gets NeedsRevision. On reload, `check_merge` returns False but `check_push` returns **True ("Push allowed by r1")**.
   - **In memory, after any failed call:** r1 is Approved and r2 is created (Pending). A failed `record_review("r2", ...)` triggers `rebuild()`, and `check_push` then returns **True**.
   - This breaks the §6 rules that the two gates are symmetric and that only the active review counts, both in memory and after reload. The fix is to have `check_push` use the same active-review lookup as `check_merge`.

2. **`resolve_unverified` doesn't check that the review is active or that the commit isn't escalated** (`ledger.py:226-241`).
   - Resolving the last item on a *superseded* PendingUnverified review flips that old record to Approved. `on_record_updated` then caches it, so `check_push` returns **True** while the active r2 is NeedsRevision.
   - Resolving items while the commit is in EscalationRequired also succeeds, when §6 says it must be rejected.

3. **Chained amend is allowed after reloading from disk.** `_strip_transient` (`storage.py:32-38`) drops every key starting with `_` before saving, which includes `_amend_depth`. After reload the depth is 0 again, so `amend(B, C)` succeeds. §4.4 explicitly says this must fail after a reload.

4. **`record_batch` rollback isn't atomic for nested data.** `clone_state` (`storage.py:22-29`) only copies one level deep. The `required_unverified`, `resolved_unverified` and `history` lists are shared between the snapshot and the live state.
   - **Repro:** a batch of `[resolve U1, record "nope"]` fails. The record is left as `PendingUnverified` with `required_unverified=[]` and a `resolved_unverified` entry, and the next save persists that.
   - The review is then stuck: resolving U1 again fails with "Unknown unverified item", and the status can never become Approved.
   - The same sharing affects `history.append` in `create_request` if the save fails. Use `copy.deepcopy`.

5. **Protected paths can be bypassed.** `is_protected_change` (`policy.py:15-23`) runs on the *raw* paths and only does `lstrip("/")`. It doesn't resolve `.` or `..` and doesn't strip a leading `./`. As a result, `./security/x.py` and `src/../auth/x.py` both allow a tier=1 same-provider approval, which then passes both merge and push. `create_request` already computes properly normalized paths (`norm_paths`), so `protected` should be computed from those.

6. **Ambiguous short SHAs aren't rejected.** `resolve_commit_sha` (`index.py:41-44`) returns the first prefix match. With commits `a1b2c3d4…01` and `a1b2c3d4…09`, `check_merge("a1b2c3d")` returns True for whichever comes first. §6 requires a `LedgerError`. The same lookup is used by `amend` and `resolve_escalation`, so those can act on the wrong commit.

## Majors

1. **Boolean `tier` is accepted.** `validate_tier` (`policy.py:9`) uses `isinstance(tier, int)`, and `True` counts as an int, so `tier=True` is stored as tier 1. It needs to also check `not isinstance(tier, bool)`.

2. **A bare string for `required_unverified` is split into characters.** `normalize_unverified` (`models.py:50`) has no `str` check, so `"U1"` becomes `['U', '1']`. §6 requires a `LedgerError`, and `normalize_changed_paths` already has the right check.

3. **Recording `PendingUnverified` clears the reopen restriction** (`ledger.py:150-152`). Any verdict other than NeedsRevision resets `revision_rounds=0` and `reopen_pending=False`. **Repro:** two NeedsRevision rounds escalate the commit, then `reopen_once`, then r3 records PendingUnverified. When r3 is superseded and r4 gets NeedsRevision, r4 returns plain `NeedsRevision` instead of re-escalating, which hands out the two fresh rounds §3 forbids. An Approved verdict that has unverified items takes the same path.

4. **One approval can be amended onto several commits.** `amend(A, B)` followed by `amend(A, C)` both succeed, because the source's `_amend_depth` stays 0. That conflicts with §4.4's "at most 1 amend per approved review". The source record should be marked as consumed.

5. **The tests miss every Blocker above.** There are no tests for: the gates after reload once a newer review supersedes an approval, chained amend after reload, ambiguous prefixes, `./` and `..` protected paths, boolean tier, bare-string unverified, batch rollback that includes a resolve, resolve on a superseded or escalated review, or PendingUnverified after reopen. The spec explicitly requires several of these.

## Minors

- `escalate()` doesn't check that `review_id` is the active request. A stale ID escalates the commit anyway and overwrites the old request's `Superseded` status (`ledger.py:254-275`).
- `create_request` accepts a 7-character prefix as a full commit SHA (`normalize_sha` doesn't require 40 characters). That can create commits keyed by a prefix that collide with other commits.
- `amend` onto a target that already has a Pending request silently replaces it without marking it `Superseded`.
- `CommitIndex.rebuild` can store a cache entry under `None` if a record has no `commit_sha` (`index.py:28-29`).
- A path that normalizes to exactly `security`, `auth` or `infra` (no trailing slash) isn't treated as protected.
- `JsonStore.save` doesn't fsync the parent directory after `os.replace`, a small durability gap for atomic replace.
- The `assert source_rec is not None` in `amend` disappears under `python -O`. It's redundant with `check_amend_eligibility`, so this is harmless.

Verdict: NEEDS_REVISION
