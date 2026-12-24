This is **not ready to merge**. While the 20 baseline tests in [test_ledger.py](file:///tmp/repo/test_ledger.py) pass, there are multiple specification violations across the modules that break security/policy enforcement, persistence invariants, and transactional atomicity.

## Blockers

1. **Stale historical approvals pass `check_push` after reload** ([index.py](file:///tmp/repo/index.py#L25-L30), [ledger.py](file:///tmp/repo/ledger.py#L395-L407))
   - `CommitIndex.rebuild()` populates `_approved_cache[sha]` for *any* historical record with `status == "Approved"` and no `required_unverified`, without checking whether it is the commit's `active_request_id`.
   - Because `check_push()` relies on `self.index.get_cached_approval(sha)` instead of evaluating `cstate["active_request_id"]` (unlike `check_merge()`), reloading from disk causes a superseded approval to pass `check_push` even when the active review is `Pending`, `NeedsRevision`, or `PendingUnverified` (violates `SPEC.md` §6).

2. **Chained amends are allowed after reloading from disk** ([storage.py](file:///tmp/repo/storage.py#L32-L38), [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77-L78))
   - Amend depth is stored under `"_amend_depth"`, but `JsonStore.save()` runs `_strip_transient()`, which strips all underscore-prefixed keys before writing JSON.
   - After reloading `ReviewLedger(path)`, `_amend_depth` defaults back to `0`, allowing unlimited chained amends (violates `SPEC.md` §4).

3. **Protected-path check runs on unnormalized paths, allowing tier=1 policy bypass** ([policy.py](file:///tmp/repo/policy.py#L16-L24), [ledger.py](file:///tmp/repo/ledger.py#L55-L57))
   - `create_request()` calls `is_protected_change(raw_paths)` before `normalize_changed_paths()`, and `is_protected_change()` only strips whitespace/leading `/` without resolving `.` or `..` segments.
   - Paths such as `./security/policy.py` or `src/../auth/login.py` are not flagged as protected, allowing `tier=1` same-provider reviews on protected paths (violates `SPEC.md` §2).

4. **`PendingUnverified` clears `reopen_pending` and resets `revision_rounds`** ([ledger.py](file:///tmp/repo/ledger.py#L143-L152))
   - In `_apply_record_one()`, the `else` branch resets `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False` for both `"Approved"` and `"PendingUnverified"`.
   - Recording `PendingUnverified` after `reopen_once` therefore clears the reopen restriction and grants two fresh rejection rounds if superseded (violates `SPEC.md` §3).

5. **`record_batch` rollback leaks partial in-memory mutations due to shallow `clone_state`** ([storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L185-L224))
   - `clone_state()` only performs shallow `dict(v)` copies of entries in `requests`, `records`, and `commits`, leaving nested lists (`required_unverified`, `resolved_unverified`, `history`) shared by reference.
   - If a batch performs a `resolve` op and a later item fails, restoring `self.state = snap` leaves the mutated nested lists in memory (violates `SPEC.md` §5).

6. **`resolve_unverified` does not reject non-active/superseded reviews or escalated commits** ([ledger.py](file:///tmp/repo/ledger.py#L226-L241))
   - `_apply_resolve_one()` never verifies that `review_id == cstate.get("active_request_id")` or that `not cstate["escalated"]`.
   - Resolving a superseded `PendingUnverified` review also updates `self.index.on_record_updated()`, polluting `_approved_cache` and allowing `check_push` to pass (violates `SPEC.md` §6).

## Majors

1. **Boolean `tier` values (`True`/`False`) are accepted** ([policy.py](file:///tmp/repo/policy.py#L9-L13))
   - `validate_tier()` checks `isinstance(tier, int)`, which is `True` for `bool` in Python (`False == 0`, `True == 1`). Booleans must be explicitly rejected with `LedgerError` (violates `SPEC.md` §2).

2. **`required_unverified` accepts a bare `str` and splits it into characters** ([models.py](file:///tmp/repo/models.py#L50-L63))
   - `normalize_unverified()` iterates directly over `items` without rejecting `str` (or enforcing `list`/`tuple`), so passing `"U1"` produces `["U", "1"]` instead of raising `LedgerError` (violates `SPEC.md` §6).

3. **Ambiguous short-SHA prefixes return the first match instead of raising `LedgerError`** ([index.py](file:///tmp/repo/index.py#L37-L45))
   - `CommitIndex.resolve_commit_sha()` returns on the first `sha.startswith(ref)` match rather than checking for multiple matches and raising `LedgerError` on ambiguity (violates `SPEC.md` §6).

## Minors

1. **`amend()` does not mark an existing `Pending` request on `new_commit_sha` as `Superseded`** ([ledger.py](file:///tmp/repo/ledger.py#L367-L371))
   - If `new_commit_sha` already had a `Pending` request, overwriting `new_cstate["active_request_id"]` leaves the prior request's status as `"Pending"` instead of `"Superseded"`.

2. **Baseline test suite coverage gaps** ([test_ledger.py](file:///tmp/repo/test_ledger.py))
   - Add regression tests covering reload-after-supersede for `check_push`, reload-after-amend, normalized protected paths (`./security/...`, `a/../auth/...`), `PendingUnverified` after `reopen_once`, `record_batch` rollback of `resolve` ops, `resolve_unverified` on superseded/escalated reviews, boolean `tier`, bare-string `required_unverified`, and ambiguous short-SHA prefixes.

Verdict: NEEDS_REVISION

