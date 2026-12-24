This implementation is **not ready to merge**. Although all 20 baseline tests in [test_ledger.py](file:///tmp/repo/test_ledger.py) pass, there are multiple critical specification violations across persistence, gate symmetry, atomicity, path normalization, escalation, and input validation.

## Blockers

1. **Chained amend limit bypassed after disk reload (`_amend_depth` stripped on save)**
   - **Where:** [storage.py](file:///tmp/repo/storage.py#L32-L38), [storage.py](file:///tmp/repo/storage.py#L64), [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77)
   - **Issue:** `JsonStore.save` runs `_strip_transient(state)`, which recursively deletes every dictionary key starting with `"_"`. Because amend depth is stored as `"_amend_depth"`, it is dropped when persisted to disk. After reloading `ReviewLedger(path)`, `source_record.get("_amend_depth", 0)` resets to `0` and chained amends (`SHA_A -> SHA_B -> SHA_C`) succeed, violating [SPEC.md §4](file:///tmp/repo/SPEC.md#L37).
   - **Secondary impact:** Because `_strip_transient` strips underscore-prefixed keys from *all* dicts—including `state["requests"]` and `state["records"]`—any user `review_id` starting with `"_"` is silently deleted on save while remaining referenced by `commits[sha]["active_request_id"]`, corrupting persisted state.
   - **Fix:** Persist `"amend_depth"` without a leading underscore and remove `_strip_transient` (or avoid stripping keys inside user-keyed mappings).

2. **`check_push` honors historical superseded approvals after reload or rollback (breaks gate symmetry)**
   - **Where:** [index.py](file:///tmp/repo/index.py#L17-L31), [ledger.py](file:///tmp/repo/ledger.py#L395-L407)
   - **Issue:** `CommitIndex.rebuild` scans every record in `state["records"].values()` and populates `_approved_cache[sha]` for any historical `Approved` record without checking whether `rec["review_id"] == state["commits"][sha]["active_request_id"]` (or whether the commit is escalated). `check_push` then trusts `self.index.get_cached_approval(sha)` without verifying the active request. If an `Approved` review (`rev-1`) is superseded by a new request (`rev-2` in `Pending`, `NeedsRevision`, or `PendingUnverified`), reloading from disk—or even triggering `self.index.rebuild(self.state)` on an in-memory exception rollback—causes `check_push` to return `True` while `check_merge` returns `False`, violating [SPEC.md §6](file:///tmp/repo/SPEC.md#L50).
   - **Fix:** In `CommitIndex.rebuild`, only inspect `state["commits"][sha]["active_request_id"]` (when not escalated), and have `check_push` evaluate the active review directly like `check_merge`.

3. **Non-atomic `record_batch` rollback due to shallow `clone_state` (in-memory mutation leak)**
   - **Where:** [storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L185-L224), [ledger.py](file:///tmp/repo/ledger.py#L235-L236)
   - **Issue:** `clone_state` performs only a shallow copy of each request/record/commit dict (`{k: dict(v) ...}`), so nested lists (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) remain aliased between `self.state` and `snap`. In `record_batch`, if an earlier `op: "resolve"` mutates `rec["required_unverified"]` and `rec["resolved_unverified"]` in place and a later item fails, rolling back `self.state = snap` leaves those nested lists mutated in memory (violating [SPEC.md §5](file:///tmp/repo/SPEC.md#L40)). The same aliasing affects `cstate["history"].append(rid)` in `create_request`/`amend` if `store.save` fails.
   - **Fix:** Use `copy.deepcopy(state)` in `clone_state`.

4. **Protected-path policy bypass on non-canonical paths (`./` and `..` segments)**
   - **Where:** [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24)
   - **Issue:** `create_request` evaluates `is_protected_change(raw_paths)` *before* calling `normalize_changed_paths(raw_paths)`, and `policy.is_protected_change` only runs `.strip().replace("\\", "/").lstrip("/")` without resolving `.` / `..` segments or stripping leading `./`. Paths like `"./security/policy.py"`, `"src/../auth/login.py"`, or `"a/b/../../infra/main.tf"` are marked `protected=False` (even though `changed_paths` stores their normalized protected form), allowing same-provider `tier=1` reviews to bypass [SPEC.md §2](file:///tmp/repo/SPEC.md#L14) and [§2 tier=1](file:///tmp/repo/SPEC.md#L19).
   - **Fix:** Normalize `changed_paths` first via `normalize_changed_paths` and use `normalize_path` inside `is_protected_change` as well.

5. **`resolve_unverified` accepts superseded/non-active reviews and escalated commits**
   - **Where:** [ledger.py](file:///tmp/repo/ledger.py#L226-L241)
   - **Issue:** `_apply_resolve_one` never checks that `rid == cstate.get("active_request_id")` or that `not cstate.get("escalated")`, violating [SPEC.md §6](file:///tmp/repo/SPEC.md#L44-L45). Resolving the last item on a superseded `PendingUnverified` review succeeds, flips the stale record to `Approved`, and calls `self.index.on_record_updated(sha, rec)`—immediately poisoning `_approved_cache` so `check_push` passes in memory despite an unapproved active request. Resolving items on an `EscalationRequired` commit also succeeds instead of raising `LedgerError`.
   - **Fix:** Reject `resolve_unverified` with `LedgerError` whenever `cstate.get("active_request_id") != rid` or `cstate.get("escalated")` is `True`.

6. **Single-reopen rule and `revision_rounds` reset by `PendingUnverified`**
   - **Where:** [ledger.py](file:///tmp/repo/ledger.py#L143-L152)
   - **Issue:** In `_apply_record_one`, the `else:` branch resets `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False` for *both* `"Approved"` and `"PendingUnverified"`. After `resolve_escalation(..., "reopen_once", ...)`, recording a `PendingUnverified` review clears the reopen restriction and grants two fresh `NeedsRevision` rounds if that review is later superseded and rejected, violating [SPEC.md §3](file:///tmp/repo/SPEC.md#L29).
   - **Fix:** Only clear `revision_rounds` and `reopen_pending` on `elif status == "Approved":` (and when `_apply_resolve_one` transitions an active `PendingUnverified` review to `Approved`).

7. **Ambiguous short-SHA prefixes silently match the first registered commit**
   - **Where:** [index.py](file:///tmp/repo/index.py#L37-L45)
   - **Issue:** `CommitIndex.resolve_commit_sha` returns the first commit in `self._commits` matching `sha.startswith(ref)` instead of checking for multiple matches. When two or more known commits share a prefix, `check_merge`, `check_push`, `amend`, and `resolve_escalation` silently resolve to whichever commit was registered first instead of raising `LedgerError`, violating [SPEC.md §6](file:///tmp/repo/SPEC.md#L49).
   - **Fix:** Collect all matching SHAs (`matches = [s for s in self._commits if s.startswith(ref)]`) and raise `LedgerError` when `len(matches) > 1` (as well as `len(matches) == 0`).

## Majors

1. **Boolean `tier` values (`True` / `False`) accepted instead of rejected**
   - **Where:** [policy.py](file:///tmp/repo/policy.py#L9-L13)
   - **Issue:** `validate_tier` checks `not isinstance(tier, int) or tier not in (0, 1, 2)`. Because `bool` subclasses `int` in Python, `tier=True` is accepted as `tier=1` and `tier=False` as `tier=0` (self-audit), violating [SPEC.md §2](file:///tmp/repo/SPEC.md#L10).
   - **Fix:** Explicitly reject booleans: `if isinstance(tier, bool) or not isinstance(tier, int) or tier not in (0, 1, 2):`.

2. **`required_unverified` accepts bare `str` (splitting characters) and non-`list`/`tuple` iterables**
   - **Where:** [models.py](file:///tmp/repo/models.py#L50-L63)
   - **Issue:** `normalize_unverified` does not validate `isinstance(items, (list, tuple))`. Passing a bare string like `required_unverified="U1"` silently iterates characters into `["U", "1"]` instead of raising `LedgerError`, violating [SPEC.md §6](file:///tmp/repo/SPEC.md#L43). Passing a non-iterable raises `TypeError` instead of `LedgerError`, and `set`/`dict` inputs are accepted.
   - **Fix:** Add `if not isinstance(items, (list, tuple)): raise LedgerError(...)`.

## Minors

1. **Raw `TypeError` / `AttributeError` leaked on malformed input types instead of `LedgerError`**
   - **Where:** [ledger.py](file:///tmp/repo/ledger.py#L55-L56), [ledger.py](file:///tmp/repo/ledger.py#L100), [models.py](file:///tmp/repo/models.py#L24-L30)
   - **Issue:** Passing a non-iterable `changed_paths` raises `TypeError` at `list(changed_paths)`; passing non-string elements (or `bytes`) raises `AttributeError` inside `is_protected_change` before `normalize_changed_paths` runs; passing an unhashable `verdict` (e.g., `["Approved"]`) raises `TypeError` on set membership lookup. Also, `normalize_sha` accepts hex strings longer than 40 characters.

2. **`escalate` accepts stale `review_id` and `amend` does not check `old_cstate["escalated"]` or supersede prior `Pending` requests on target**
   - **Where:** [ledger.py](file:///tmp/repo/ledger.py#L254-L275), [ledger.py](file:///tmp/repo/ledger.py#L327-L331), [ledger.py](file:///tmp/repo/ledger.py#L367-L371)
   - **Issue:** Calling `escalate` with a superseded `review_id` escalates the commit while leaving the active request/record status unchanged (e.g., `"Approved"`), and `amend` does not check `old_cstate["escalated"]`. Additionally, when `amend` targets a `new_commit_sha` that already has an active `Pending` request, that old request is not transitioned to `"Superseded"`.

3. **Test suite coverage gaps in [test_ledger.py](file:///tmp/repo/test_ledger.py)**
   - **Issue:** Add regression tests covering chained `amend` after reload, `check_push` after reload when an approval was superseded, `record_batch` rollback after `op: "resolve"`, `./` and `..` protected paths, boolean `tier`, bare `str` `required_unverified`, `PendingUnverified` after `reopen_once`, `resolve_unverified` on superseded/escalated reviews, and ambiguous short-SHA prefixes.

Verdict: NEEDS_REVISION

