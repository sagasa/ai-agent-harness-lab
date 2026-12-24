This implementation is **not ready to merge**. While all 20 baseline tests in [test_ledger.py](file:///tmp/repo/test_ledger.py) pass, a review against [SPEC.md](file:///tmp/repo/SPEC.md) turns up multiple critical spec violations and gate bypasses across [models.py](file:///tmp/repo/models.py), [storage.py](file:///tmp/repo/storage.py), [index.py](file:///tmp/repo/index.py), [policy.py](file:///tmp/repo/policy.py), and [ledger.py](file:///tmp/repo/ledger.py).

## Blockers

1. **`check_push` resurrects historical/superseded approvals after reload or rollback (asymmetric gates)** — [index.py](file:///tmp/repo/index.py#L17-L30), [ledger.py](file:///tmp/repo/ledger.py#L395-L407)
   - `CommitIndex.rebuild` scans every historical record in `state["records"].values()` and caches any record with `status == "Approved"` and no `required_unverified`, without checking whether `rec["review_id"] == state["commits"][sha]["active_request_id"]` or whether the commit is escalated.
   - `check_push` reads `self.index.get_cached_approval(sha)` instead of inspecting the commit's active review like `check_merge` does.
   - **Impact:** If `rev-1` was `Approved` and later superseded by `rev-2` (`Pending`, `NeedsRevision`, or `PendingUnverified`), reloading `ReviewLedger(path)` from disk—or triggering `self.index.rebuild(self.state)` via *any* exception rollback—repopulates `_approved_cache[sha]` with `rev-1`, causing `check_push` to return `(True, ...)` while `check_merge` returns `(False, ...)`. Violates SPEC §1 and §6.
   - **Fix:** In `CommitIndex.rebuild`, populate `_approved_cache` exclusively from each non-escalated commit's `active_request_id` record; in `check_push`, evaluate `self.state["records"].get(cstate["active_request_id"])` symmetrically with `check_merge`.

2. **Protected-path enforcement bypassed by unnormalized paths (`.`, `..`, `./`)** — [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24)
   - `create_request` calls `is_protected_change(raw_paths)` *before* `normalize_changed_paths(raw_paths)`, and `is_protected_change` only runs `.strip().replace("\\", "/").lstrip("/")` without resolving `.` or `..` segments.
   - **Impact:** Paths such as `"./security/policy.py"`, `"foo/../auth/login.py"`, or `"/./infra/main.tf"` are stored as `protected=False`, allowing `tier=1` same-provider reviews on protected paths (violating SPEC §2). Conversely, `"security/../app.py"` is falsely flagged as protected.
   - **Fix:** Normalize paths via `normalize_changed_paths` first and have `is_protected_change` normalize each path with `models.normalize_path` before checking `PROTECTED_PREFIXES`.

3. **Chained amend limit (`amend_depth <= 1`) is lost after reloading from disk** — [storage.py](file:///tmp/repo/storage.py#L32-L38), [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77-L78)
   - `ledger.py` stores amend depth under `"_amend_depth"`, and `policy.check_amend_eligibility` checks `source_record.get("_amend_depth", 0) >= 1`.
   - However, `JsonStore.save` passes state through `_strip_transient`, which strips all keys starting with `"_"`.
   - **Impact:** After reloading `ReviewLedger(path)` from disk, `"_amend_depth"` is gone and defaults back to `0`, allowing chained amends (`amend(SHA_B, SHA_C, ...)`) to succeed. Violates SPEC §4.
   - **Fix:** Persist this field under a non-transient key (e.g., `"amend_depth"`), and optionally also guard on `"amended_from"`.

4. **`record_batch` rollback is not atomic for nested mutable state (`clone_state` is shallow)** — [storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L185-L224), [ledger.py](file:///tmp/repo/ledger.py#L235-L236)
   - `clone_state` only performs a one-level copy (`{k: dict(v) ...}`), so nested lists/dicts (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) are shared between `snap` and `self.state`.
   - **Impact:** In `record_batch`, if an earlier `"op": "resolve"` mutates `rec["required_unverified"].remove(target)` and `rec["resolved_unverified"].append(...)` and a subsequent item fails validation, restoring `self.state = snap` leaves those list mutations intact in memory (e.g., reverting `status` to `PendingUnverified` while `required_unverified` is now `[]`) and persists them on the next save. The same shared-list mutation affects `cstate["history"].append(...)` if `store.save()` fails in `create_request` or `amend`. Violates SPEC §5.
   - **Fix:** Use `copy.deepcopy(state)` in `clone_state`.

5. **`resolve_unverified` allows resolving superseded reviews and escalated commits (and poisons `check_push`)** — [ledger.py](file:///tmp/repo/ledger.py#L226-L241)
   - `_apply_resolve_one` never checks that `rid == cstate.get("active_request_id")` or that `not cstate.get("escalated")`.
   - **Impact:**
     1. Calling `resolve_unverified` on a superseded `PendingUnverified` review succeeds instead of raising `LedgerError`, transitions the historical record to `Approved`, and calls `self.index.on_record_updated(sha, rec)`—overwriting `_approved_cache[sha]` so `check_push` immediately passes even when the commit's active review is `Pending` or `NeedsRevision`.
     2. Calling `resolve_unverified` on a commit currently in `EscalationRequired` succeeds and clears `required_unverified` items before escalation is resolved. Violates SPEC §6.
   - **Fix:** Verify `cstate.get("active_request_id") == rid` and `not cstate.get("escalated")` before mutating the record.

6. **`PendingUnverified` clears `reopen_once` and resets `revision_rounds` to `0`** — [ledger.py](file:///tmp/repo/ledger.py#L143-L152)
   - In `_apply_record_one`, the `else:` branch executes for both `"Approved"` and `"PendingUnverified"`, resetting `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`.
   - **Impact:** After `resolve_escalation(sha, "reopen_once", ...)`, recording a `PendingUnverified` review clears `reopen_pending` and zeroes `revision_rounds`. If that review is then superseded without verification, the commit gets two fresh `NeedsRevision` rounds before re-escalating. Violates SPEC §3.
   - **Fix:** Only reset `revision_rounds = 0` and `reopen_pending = False` when `status == "Approved"` (and likewise when `_apply_resolve_one` transitions an active `PendingUnverified` review to `"Approved"`).

7. **Ambiguous short-SHA prefixes silently match the first commit instead of raising `LedgerError`** — [index.py](file:///tmp/repo/index.py#L37-L45)
   - `resolve_commit_sha` returns immediately on the first `sha.startswith(ref)` match without checking whether additional commits share the same prefix.
   - **Impact:** When two commits share a >=7-char prefix, `check_merge`, `check_push`, `amend`, and `resolve_escalation` silently operate on whichever commit was registered first (e.g., passing `check_merge`/`check_push` via an approved sibling commit). Violates SPEC §6.
   - **Fix:** Collect all matching SHAs (`matches = [s for s in self._commits if s.startswith(ref)]`) and raise `LedgerError` if `len(matches) != 1`.

## Majors

1. **Boolean values (`True`/`False`) are accepted as `tier`** — [policy.py](file:///tmp/repo/policy.py#L9-L13)
   - Because `bool` is a subclass of `int` in Python, `validate_tier(True)` returns `1` and `validate_tier(False)` returns `0` (silently activating `tier=0` self-audit or `tier=1` fallback). Violates SPEC §2 ("boolean values such as `True` or `False` MUST be rejected with `LedgerError`").
   - **Fix:** Guard with `if isinstance(tier, bool) or not isinstance(tier, int) or tier not in (0, 1, 2): raise LedgerError(...)`.

2. **`normalize_unverified` accepts bare strings (splitting characters) and non-list/tuple iterables** — [models.py](file:///tmp/repo/models.py#L50-L63)
   - Passing `required_unverified="U1"` iterates character-by-character and produces `["U", "1"]` (and `""` silently yields `[]`) instead of raising `LedgerError`. Passing a `dict`/`set` is also accepted, while a non-iterable raises `TypeError` instead of `LedgerError`. Violates SPEC §6 ("`required_unverified` MUST be a list/tuple of non-empty strings").
   - **Fix:** Reject anything where `not isinstance(items, (list, tuple))` with `LedgerError`.

## Minors

- **`escalate` does not check that `review_id` is active, and `amend` does not check `old_cstate["escalated"]`** — [ledger.py](file:///tmp/repo/ledger.py#L254-L275), [ledger.py](file:///tmp/repo/ledger.py#L327-L331): Escalating a superseded `review_id` sets `cstate["escalated"] = True` while mutating the stale request/record instead of the active one, leaving the active record's status as `"Approved"` so `amend(old_sha, ...)` can still carry forward an approval from an escalated commit.
- **Invalid argument types can leak `TypeError`/`AttributeError` instead of `LedgerError`** — [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [ledger.py](file:///tmp/repo/ledger.py#L100), [ledger.py](file:///tmp/repo/ledger.py#L280), [models.py](file:///tmp/repo/models.py#L42-L47): Non-iterable `changed_paths` raises `TypeError` at `list(changed_paths)`, non-string items in `changed_paths` raise `AttributeError` in `is_protected_change`, and unhashable `verdict`/`decision` values raise `TypeError` on membership checks (SPEC §1 expects `LedgerError` on invariant violations).
- **`normalize_sha` lacks an upper-bound length check** — [models.py](file:///tmp/repo/models.py#L24-L30): Accepts hex strings longer than 40 characters (SPEC §6 specifies a 40-char SHA or >=7-char prefix).
- **`amend` does not mark an existing `Pending` request on `new_commit_sha` as `Superseded`** — [ledger.py](file:///tmp/repo/ledger.py#L367-L371): Unlike `create_request`, replacing `new_cstate["active_request_id"]` leaves a prior `Pending` request on `new_commit_sha` with `status == "Pending"`.
- **Test coverage gaps** — [test_ledger.py](file:///tmp/repo/test_ledger.py): Add regression tests for all 9 Blockers/Majors above (post-reload `check_push` after superseded approval, post-reload chained `amend`, `record_batch` rollback with `"op": "resolve"`, `./`/`..` protected paths, `tier=True`/`False`, bare `str` `required_unverified`, `PendingUnverified` after `reopen_once`, `resolve_unverified` on superseded/escalated reviews, and ambiguous short-SHA prefixes).

Verdict: NEEDS_REVISION

