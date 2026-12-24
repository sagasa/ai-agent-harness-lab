## Blockers

1. **`check_push` gate bypass after reload via stale `_approved_cache` (`index.py:25-30`, `ledger.py:395-407`)**
   - **Spec violation**: `SPEC.md:50` requires `check_merge` and `check_push` to evaluate **only** the commit's current active review, both in memory and after reloading from disk.
   - **Root cause**: `CommitIndex.rebuild()` ([index.py:25-30](file:///tmp/repo/index.py#L25-L30)) scans all historical `state["records"].values()` and caches any `"Approved"` record in `self._approved_cache[sha]` without verifying `rec["review_id"] == state["commits"][sha]["active_request_id"]`. `ReviewLedger.check_push()` ([ledger.py:402-407](file:///tmp/repo/ledger.py#L402-L407)) trusts `self.index.get_cached_approval(sha)` instead of inspecting `active_request_id` like `check_merge()` does.
   - **Minimal counterexample**:
     1. `create_request("rev-1", SHA_A, "claude")` → `record_review("rev-1", "codex", "Approved")`.
     2. `create_request("rev-2", SHA_A, "claude")` → `record_review("rev-2", "codex", "NeedsRevision")` (or leave `rev-2` `Pending`).
     3. `reloaded = ReviewLedger(db_path)`.
     4. `reloaded.check_merge(SHA_A)` returns `(False, ...)`, but `reloaded.check_push(SHA_A)` returns `(True, "Push allowed by rev-1")`.

2. **Chained `amend` bypass after reload due to `_amend_depth` being stripped on save (`storage.py:32-38,64`, `ledger.py:365`, `policy.py:77`)**
   - **Spec violation**: `SPEC.md:37` mandates at most 1 amend per approved review (`amend_depth <= 1`), including after reloading `ReviewLedger(path)` from disk.
   - **Root cause**: `amend()` stores depth under `"_amend_depth"` ([ledger.py:365](file:///tmp/repo/ledger.py#L365)) and `check_amend_eligibility()` reads `source_rec.get("_amend_depth", 0)` ([policy.py:77](file:///tmp/repo/policy.py#L77)). However, `JsonStore.save()` calls `_strip_transient(state)` ([storage.py:32-38](file:///tmp/repo/storage.py#L32-L38), [storage.py:64](file:///tmp/repo/storage.py#L64)), which deletes all underscore-prefixed keys before writing JSON.
   - **Minimal counterexample**:
     1. Approve `SHA_A`, then `ledger.amend(SHA_A, SHA_B, "typo", verified_cmd_ok=True)`.
     2. `reloaded = ReviewLedger(db_path)`.
     3. `reloaded.amend(SHA_B, SHA_C, "second amend", verified_cmd_ok=True)` succeeds instead of raising `LedgerError`.

3. **Protected-path bypass at `tier=1` via unnormalized path check (`ledger.py:55-57`, `policy.py:16-24`)**
   - **Spec violation**: `SPEC.md:14,19` defines protected paths using their **normalized** POSIX form (resolving `.` and `..` and stripping leading `./` or `/`) and forbids `tier=1` same-provider review if any normalized path is protected.
   - **Root cause**: `create_request()` calls `is_protected_change(raw_paths)` *before* `normalize_changed_paths(raw_paths)` ([ledger.py:55-57](file:///tmp/repo/ledger.py#L55-L57)), and `is_protected_change()` ([policy.py:20-23](file:///tmp/repo/policy.py#L20-L23)) only runs `.strip().replace("\\", "/").lstrip("/")` without `posixpath.normpath` or stripping `./`.
   - **Minimal counterexample**:
     1. `create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py"])` (or `["src/../auth/login.py"]`).
     2. `record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)` succeeds because `req["protected"]` was stored as `False`.

4. **`reopen_once` restriction bypassed by recording `PendingUnverified` (`ledger.py:143-152`)**
   - **Spec violation**: `SPEC.md:29` explicitly requires that recording `PendingUnverified` MUST NOT clear the `reopen_once` restriction or reset `revision_rounds` to `0` so as to grant two fresh rejection rounds.
   - **Root cause**: In `_apply_record_one()` ([ledger.py:150-152](file:///tmp/repo/ledger.py#L150-L152)), any status other than `"NeedsRevision"`—including `"PendingUnverified"`—executes `cstate["revision_rounds"] = 0; cstate["reopen_pending"] = False`.
   - **Minimal counterexample**:
     1. Trigger `EscalationRequired` via two `NeedsRevision` rounds, then `resolve_escalation(SHA_A, "reopen_once", "retry")`.
     2. `create_request("rev-3", SHA_A, "claude")` → `record_review("rev-3", "codex", "Approved", required_unverified=["U1"])` (`PendingUnverified` clears `reopen_pending` and resets `revision_rounds` to `0`).
     3. `create_request("rev-4", SHA_A, "claude")` → `record_review("rev-4", "codex", "NeedsRevision")` does **not** escalate (`revision_rounds` becomes `1`), granting a second rejection round.

5. **Non-atomic `record_batch` rollback corrupts in-memory nested lists (`storage.py:22-29`, `ledger.py:189-241`)**
   - **Spec violation**: `SPEC.md:40` requires that a failed `record_batch` leaves neither disk state nor in-memory state (including nested lists/dicts inside existing records and commits) mutated.
   - **Root cause**: `clone_state()` ([storage.py:22-29](file:///tmp/repo/storage.py#L22-L29)) only performs a shallow `dict(v)` copy of each request/record/commit entry. Nested lists (`required_unverified`, `resolved_unverified`, `history`) are shared between `self.state` and `snap`. When `_apply_resolve_one()` mutates `rec["required_unverified"].remove(target)` and `rec["resolved_unverified"].append(...)` in place ([ledger.py:235-236](file:///tmp/repo/ledger.py#L235-L236)) and a subsequent batch item fails, `self.state = snap` retains the mutated lists.
   - **Minimal counterexample**:
     1. Record `rev-1` as `PendingUnverified` with `required_unverified=["U1", "U2"]`.
     2. Call `record_batch([{"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ok"}, {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"}])`.
     3. `LedgerError` is raised, but in memory `self.state["records"]["rev-1"]["required_unverified"]` is now `["U2"]` and `resolved_unverified` contains `U1`.

6. **`resolve_unverified` accepts superseded reviews and `EscalationRequired` commits, and can poison `_approved_cache` (`ledger.py:226-241`)**
   - **Spec violation**: `SPEC.md:44-45` requires `resolve_unverified` to reject non-active/superseded `review_id` and commits currently in `EscalationRequired`.
   - **Root cause**: `_apply_resolve_one()` ([ledger.py:226-241](file:///tmp/repo/ledger.py#L226-L241)) never checks `cstate["active_request_id"] == rid` or `cstate["escalated"]`. Resolving the last item on a superseded `PendingUnverified` review flips it to `"Approved"` and calls `self.index.on_record_updated(sha, rec)`, overwriting `_approved_cache[sha]` and allowing `check_push` to pass even when the active request is `Pending` or `NeedsRevision`.
   - **Minimal counterexample**:
     1. `create_request("rev-1", SHA_A, "claude")` → `record_review("rev-1", "codex", "Approved", required_unverified=["U1"])`.
     2. `create_request("rev-2", SHA_A, "claude")` (supersedes `rev-1`; `rev-2` is `Pending`).
     3. `resolve_unverified("rev-1", "U1", "passed")` succeeds instead of raising `LedgerError`, and `check_push(SHA_A)` now returns `(True, "Push allowed by rev-1")`.

7. **Ambiguous short-SHA prefixes silently return the first match instead of raising `LedgerError` (`index.py:37-45`)**
   - **Spec violation**: `SPEC.md:49` requires raising `LedgerError` if a short-SHA prefix matches more than one known commit.
   - **Root cause**: `CommitIndex.resolve_commit_sha()` ([index.py:42-44](file:///tmp/repo/index.py#L42-L44)) returns on the first `sha.startswith(ref)` hit instead of checking for multiple matches.
   - **Minimal counterexample**:
     1. Register `SHA_1 = "abcdef1000000000000000000000000000000001"` (Approved) and `SHA_2 = "abcdef1000000000000000000000000000000002"` (Pending).
     2. `check_merge("abcdef1")` returns `(True, ...)` instead of raising `LedgerError`.

## Majors

1. **Boolean `tier` values (`True`/`False`) accepted instead of rejected (`policy.py:9-13`)**
   - **Spec violation**: `SPEC.md:10` explicitly requires rejecting boolean values (`True`, `False`) with `LedgerError`.
   - **Root cause**: `validate_tier()` ([policy.py:11](file:///tmp/repo/policy.py#L11)) checks `isinstance(tier, int)` without `isinstance(tier, bool)`. Because `bool` subclasses `int` in Python, `tier=True` is accepted as `1` and `tier=False` is accepted as `0` (`self_audit=True`).
   - **Minimal counterexample**: `record_review("rev-1", "claude", "Approved", tier=False)` succeeds with `tier=0, self_audit=True`.

2. **Bare `str` passed to `required_unverified` splits into characters instead of raising `LedgerError` (`models.py:50-63`)**
   - **Spec violation**: `SPEC.md:43` requires `required_unverified` to be a list/tuple of non-empty strings and explicitly forbids accepting a bare `str`.
   - **Root cause**: `normalize_unverified()` ([models.py:50-63](file:///tmp/repo/models.py#L50-L63)) iterates over `items` without checking `isinstance(items, (list, tuple))` (or rejecting `str`).
   - **Minimal counterexample**: `record_review("rev-1", "codex", "Approved", required_unverified="U1")` succeeds and stores `required_unverified=["U", "1"]`.

## Minors

1. **Non-string element in `changed_paths` raises `AttributeError` instead of `LedgerError` (`ledger.py:55-56`, `policy.py:21`)**: Because `is_protected_change()` runs before `normalize_changed_paths()` and calls `raw.strip()` without type checking, `changed_paths=[123]` raises `AttributeError` instead of `LedgerError` (`SPEC.md:6`).
2. **Test suite blind spots ([test_ledger.py](file:///tmp/repo/test_ledger.py))**: Existing tests only check `check_push` superseding and chained `amend` in memory (never after `ReviewLedger(db_path)` reload), only test `record_batch` rollback for new records (not in-place `resolve` mutations), and omit tests for boolean `tier`, unnormalized protected paths, bare-string `required_unverified`, ambiguous short-SHA prefixes, `reopen_once` + `PendingUnverified`, and `resolve_unverified` on superseded/escalated reviews.

## Required-Unverified

- None; all findings above were verified directly against the source code and `SPEC.md`.

## Notes

- Per `SPEC.md` Section 7, single-host JSON storage, lack of multi-process file locking, and lack of cryptographic signing/RBAC are intentional v1 non-goals and were excluded from findings.

Verdict: NEEDS_REVISION

