The implementation is **not ready to merge**. Although all 20 baseline tests in [test_ledger.py](file:///tmp/repo/test_ledger.py) pass, there are multiple cross-module specification violations affecting merge/push gate symmetry, persistence across reloads, protected-path enforcement, transactional atomicity, and escalation/reopen invariants.

## Blockers

1. **Stale historical approvals bypass `check_push` after reload or rollback** ([index.py](file:///tmp/repo/index.py#L17-L31), [ledger.py](file:///tmp/repo/ledger.py#L395-L407))
   - `CommitIndex.rebuild()` populates `_approved_cache[sha]` from *every* record in `state["records"].values()` with `status == "Approved"` without checking whether that record is the commit's `active_request_id` (or whether the commit is escalated).
   - Unlike `check_merge()`, `check_push()` relies on `self.index.get_cached_approval(sha)` instead of inspecting `cstate["active_request_id"]`.
   - **Impact:** If `rev-1` was `Approved` and later superseded by `rev-2` (`Pending`, `NeedsRevision`, or `PendingUnverified`), reloading `ReviewLedger(path)` from disk—or triggering any exception rollback that calls `self.index.rebuild(self.state)`—causes `check_push()` to return `(True, "Push allowed by rev-1")` while `check_merge()` returns `False`. Violates [SPEC.md §6](file:///tmp/repo/SPEC.md#L48-L51).
   - **Fix:** Have `check_push()` evaluate `cstate["active_request_id"]` directly (sharing gate logic with `check_merge()`), and restrict `CommitIndex.rebuild()` to only cache each commit's active, non-escalated approved record.

2. **Chained `amend` bypasses `amend_depth <= 1` after reload from disk** ([storage.py](file:///tmp/repo/storage.py#L32-L38), [storage.py](file:///tmp/repo/storage.py#L64), [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77))
   - Amend depth is stored under the underscore-prefixed key `"_amend_depth"`, but `JsonStore.save()` passes state through `_strip_transient()`, which strips all `"_*"` keys before writing JSON.
   - **Impact:** After reloading `ReviewLedger(path)`, `source_record.get("_amend_depth", 0)` evaluates to `0`, allowing unlimited chained amends (`A -> B -> reload -> C -> ...`). Violates [SPEC.md §4](file:///tmp/repo/SPEC.md#L37).
   - **Fix:** Persist the field as `"amend_depth"` (without a leading underscore) across `ledger.py` and `policy.py`.

3. **Protected-path enforcement runs before normalization, bypassing `tier=1` restrictions** ([ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24))
   - `create_request()` calls `is_protected_change(raw_paths)` *before* `normalize_changed_paths(raw_paths)`, and `is_protected_change()` only strips whitespace/leading `/` without resolving `.` or `..` segments or stripping leading `./`.
   - **Impact:** Paths such as `./security/policy.py`, `src/../auth/login.py`, or `a/b/../../infra/main.tf` are marked `protected=False` even though `changed_paths` stores their normalized protected forms, allowing same-provider `tier=1` approvals on protected paths. Conversely, `security/../src/app.py` is falsely marked `protected=True`. Violates [SPEC.md §2](file:///tmp/repo/SPEC.md#L14-L19).
   - **Fix:** Normalize `changed_paths` first via `normalize_changed_paths()` and run `is_protected_change()` on the normalized paths (or normalize inside `is_protected_change()`).

4. **Shallow copy in `clone_state()` breaks `record_batch()` atomicity and corrupts in-memory state** ([storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L185-L224))
   - `clone_state()` only shallow-copies each inner dict (`dict(v)`), leaving nested lists (`required_unverified`, `resolved_unverified`, `changed_paths`, `history`) shared by reference between `self.state` and `snap`.
   - **Impact:** If a `record_batch()` resolves an unverified item (mutating `required_unverified` / `resolved_unverified` in place) and a subsequent item fails, rollback restores top-level keys (`status="PendingUnverified"`) while keeping the mutated lists (`required_unverified=[]`, `resolved_unverified=[...]`), leaving the record permanently corrupted in memory. Failed `store.save()` calls in `create_request()` / `amend()` similarly leak `history.append(rid)`. Violates [SPEC.md §5](file:///tmp/repo/SPEC.md#L39-L40).
   - **Fix:** Use `copy.deepcopy(state)` in `clone_state()`.

5. **`resolve_unverified()` allows superseded/non-active `review_id` and escalated commits (and can poison `check_push`)** ([ledger.py](file:///tmp/repo/ledger.py#L226-L241), [index.py](file:///tmp/repo/index.py#L51-L56))
   - `_apply_resolve_one()` never verifies that `rid == cstate["active_request_id"]` or that `not cstate["escalated"]`.
   - **Impact:** Resolving an item on a superseded `PendingUnverified` review succeeds instead of raising `LedgerError`, transitions the historical record to `Approved`, and invokes `self.index.on_record_updated(sha, rec)`, which overwrites `_approved_cache[sha]` so `check_push()` returns `True` even while the active review is `NeedsRevision`. It also permits modifying records on commits in `EscalationRequired`. Violates [SPEC.md §6](file:///tmp/repo/SPEC.md#L44-L47).
   - **Fix:** Reject any `review_id` that is not `cstate.get("active_request_id")` or whose commit has `cstate["escalated"] is True`.

6. **Ambiguous short-SHA prefixes silently match the first commit instead of raising `LedgerError`** ([index.py](file:///tmp/repo/index.py#L37-L45))
   - `CommitIndex.resolve_commit_sha()` returns on the first `sha.startswith(ref)` hit instead of checking for multiple matches.
   - **Impact:** When two commits share a `>= 7`-char prefix, `check_merge()`, `check_push()`, `resolve_escalation()`, and `amend()` silently act on whichever commit was registered first (e.g., passing `check_merge` / `check_push` for an unapproved commit that shares a prefix with an approved one). Violates [SPEC.md §6](file:///tmp/repo/SPEC.md#L49).
   - **Fix:** Collect all prefix matches (`[sha for sha in self._commits if sha.startswith(ref)]`) and raise `LedgerError` if `len(matches) > 1` (or `0`).

7. **`PendingUnverified` clears `reopen_pending` and resets `revision_rounds`, bypassing the single-reopen rule** ([ledger.py](file:///tmp/repo/ledger.py#L143-L153))
   - In `_apply_record_one()`, the `else:` branch runs for both `Approved` and `PendingUnverified`, setting `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`.
   - **Impact:** After `resolve_escalation(..., "reopen_once", ...)`, recording a `PendingUnverified` review clears the reopen restriction; superseding it and recording `NeedsRevision` then takes two fresh rejection rounds to re-escalate instead of escalating immediately. Violates [SPEC.md §3](file:///tmp/repo/SPEC.md#L29).
   - **Fix:** Only reset `revision_rounds = 0` and `reopen_pending = False` when `status == "Approved"` (and similarly inside `_apply_resolve_one()` when clearing the final item transitions an active `PendingUnverified` review to `Approved`).

## Majors

1. **`validate_tier()` accepts boolean values (`True` / `False`)** ([policy.py](file:///tmp/repo/policy.py#L9-L13))
   - Because `bool` is a subclass of `int` in Python, `tier=True` is accepted as `tier=1` and `tier=False` is accepted as `tier=0` (self-audit). Violates [SPEC.md §2](file:///tmp/repo/SPEC.md#L10).
   - **Fix:** Reject `isinstance(tier, bool)` before the `isinstance(tier, int)` check.

2. **`normalize_unverified()` splits bare strings into characters and accepts arbitrary iterables** ([models.py](file:///tmp/repo/models.py#L50-L63))
   - Passing `required_unverified="U1"` iterates character-by-character and produces `["U", "1"]` instead of raising `LedgerError`. Non-iterable inputs raise `TypeError` instead of `LedgerError`, and non-list/tuple iterables (`dict`, `set`) are not rejected. Violates [SPEC.md §6](file:///tmp/repo/SPEC.md#L43).
   - **Fix:** Enforce `if not isinstance(items, (list, tuple)): raise LedgerError(...)`.

3. **Invalid `changed_paths` inputs raise `TypeError` / `AttributeError` instead of `LedgerError`** ([ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L20-L21), [models.py](file:///tmp/repo/models.py#L42-L47))
   - Passing a non-iterable (e.g., `123`) raises `TypeError` at `list(changed_paths)`, and passing non-string elements (e.g., `[123]` or `b"security/a.py"`) raises `AttributeError` on `raw.strip()` inside `is_protected_change()` before `normalize_changed_paths()` validates elements. Violates [SPEC.md §1](file:///tmp/repo/SPEC.md#L6).
   - **Fix:** Validate `changed_paths` via `normalize_changed_paths()` first, rejecting `str`/`bytes` and non-iterables with `LedgerError`.

## Minors

1. **`escalate()` does not reject stale/superseded `review_id`, and `amend()` does not check `old_cstate["escalated"]`** ([ledger.py](file:///tmp/repo/ledger.py#L254-L275), [ledger.py](file:///tmp/repo/ledger.py#L327-L331))
   - Escalating an older superseded `review_id` sets `cstate["escalated"] = True` while leaving the active `Approved` record's `status` as `"Approved"`, which allows `amend()` to carry approval off an escalated commit.
2. **`resolve_unverified()` does not check `rec["status"] == "PendingUnverified"`** ([ledger.py](file:///tmp/repo/ledger.py#L226-L241))
   - If a `NeedsRevision` review carries `required_unverified` entries, `resolve_unverified()` still mutates its lists rather than rejecting resolution on non-`PendingUnverified` reviews.
3. **`normalize_sha()` does not enforce the 40-character maximum length** ([models.py](file:///tmp/repo/models.py#L24-L30))
   - Accepts hex strings longer than 40 characters despite [SPEC.md §6](file:///tmp/repo/SPEC.md#L49) specifying a 40-char SHA or prefix (`>= 7` hex chars).
4. **`amend()` does not supersede a `Pending` request on `new_commit_sha` and truncates `new_sha` in `new_rid`** ([ledger.py](file:///tmp/repo/ledger.py#L335-L371))
   - Overwriting `new_cstate["active_request_id"]` leaves any prior `Pending` request on `new_commit_sha` with `status == "Pending"` instead of `"Superseded"` (and leaves `reopen_pending` untouched). Using `new_sha[:12]` in `new_rid` can also collide across targets sharing a 12-char prefix.
5. **Test coverage gaps in [test_ledger.py](file:///tmp/repo/test_ledger.py)**
   - Add regression tests covering every Blocker and Major above: reload-after-supersede `check_push`, chained `amend` after reload, normalized protected paths (`./`, `..`), `record_batch` rollback after `resolve`, `resolve_unverified` on superseded/escalated commits, ambiguous short-SHA prefixes, `reopen_once` + `PendingUnverified`, boolean `tier`, and bare-string `required_unverified`.

Verdict: NEEDS_REVISION

