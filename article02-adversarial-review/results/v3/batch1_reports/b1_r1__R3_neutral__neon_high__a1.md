## Blockers

1. **`check_push` accepts superseded historical approvals after reload or after any exception rollback (SPEC §§1, 6)**
   - **Evidence:** [index.py](file:///tmp/repo/index.py#L17-L30), [ledger.py](file:///tmp/repo/ledger.py#L395-L407), and rollback calls at [ledger.py](file:///tmp/repo/ledger.py#L87), [ledger.py](file:///tmp/repo/ledger.py#L182), [ledger.py](file:///tmp/repo/ledger.py#L219), [ledger.py](file:///tmp/repo/ledger.py#L223), [ledger.py](file:///tmp/repo/ledger.py#L251), [ledger.py](file:///tmp/repo/ledger.py#L274), [ledger.py](file:///tmp/repo/ledger.py#L312), [ledger.py](file:///tmp/repo/ledger.py#L377).
   - **Defect:** `CommitIndex.rebuild()` caches *any* historical record in `state["records"].values()` with `status == "Approved"` and empty `required_unverified`, ignoring `state["commits"][sha]["active_request_id"]`. Because `check_push()` relies on `self.index.get_cached_approval(sha)` instead of inspecting the commit's active request, `check_push` diverges from `check_merge` and authorizes pushes using superseded approvals both after `ReviewLedger(path)` reload and **in memory** immediately after any failed operation triggers `self.index.rebuild(self.state)`.
   - **Minimal counterexample:**
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "codex", "Approved")
     ledger.create_request("rev-2", SHA_A, "claude")
     ledger.record_review("rev-2", "codex", "NeedsRevision")
     reloaded = ReviewLedger(db_path)
     reloaded.check_merge(SHA_A)  # (False, 'Active review rev-2 is NeedsRevision')
     reloaded.check_push(SHA_A)   # (True, 'Push allowed by rev-1')  <-- VIOLATION
     # Also in memory without reload after any failed op:
     try: ledger.record_review("missing", "codex", "Approved")
     except LedgerError: pass
     ledger.check_push(SHA_A)     # (True, 'Push allowed by rev-1')  <-- VIOLATION
     ```

2. **Chained `amend` succeeds after reloading from disk (SPEC §4.4)**
   - **Evidence:** [storage.py](file:///tmp/repo/storage.py#L32-L38), [storage.py](file:///tmp/repo/storage.py#L64), [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77-L78).
   - **Defect:** `amend` tracks depth under the underscore-prefixed key `"_amend_depth"`, and `check_amend_eligibility()` enforces `source_record.get("_amend_depth", 0) >= 1`. However, `JsonStore.save()` passes state through `_strip_transient()`, which strips all `"_"`-prefixed keys before writing JSON. On reload, `"_amend_depth"` is absent, defaults to `0`, and unlimited chained amends succeed.
   - **Minimal counterexample:**
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "codex", "Approved")
     ledger.amend(SHA_A, SHA_B, "fix typo", verified_cmd_ok=True)
     reloaded = ReviewLedger(db_path)
     reloaded.amend(SHA_B, SHA_C, "chained amend", verified_cmd_ok=True)  # SUCCEEDS; MUST raise LedgerError
     ```

3. **Non-atomic `record_batch` rollback corrupts in-memory nested lists (SPEC §5)**
   - **Evidence:** [storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L189), [ledger.py](file:///tmp/repo/ledger.py#L235-L236).
   - **Defect:** `clone_state()` only shallow-copies each request/record/commit dict (`dict(v)`), sharing nested `list` objects (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) between `snap` and `self.state`. When a batch runs `op="resolve"` on an existing record and a later item fails, `_apply_resolve_one()` mutates `required_unverified` and `resolved_unverified` in place; rollback restores `status="PendingUnverified"` while keeping the mutated lists (permanently wedging the record if its last item was removed).
   - **Minimal counterexample:**
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1"])
     try:
         ledger.record_batch([
             {"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ok"},
             {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"},
         ])
     except LedgerError:
         pass
     # In-memory state is now corrupted:
     # status == 'PendingUnverified', required_unverified == [], resolved_unverified == [{'item_id': 'U1', 'evidence': 'ok'}]
     ```

4. **Protected-path normalization bypassed for `tier=1` same-provider reviews (SPEC §2)**
   - **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24), [models.py](file:///tmp/repo/models.py#L33-L39).
   - **Defect:** `create_request()` calls `is_protected_change(raw_paths)` *before* `normalize_changed_paths(raw_paths)`, and `is_protected_change()` never resolves `.` / `..` or strips leading `./` via `normalize_path()` / `posixpath.normpath()`. Protected paths like `./security/policy.py` or `src/../auth/login.py` evaluate as `protected=False`, permitting forbidden `tier=1` same-provider approvals (and `security/../README.md` falsely evaluates as `protected=True`).
   - **Minimal counterexample:**
     ```python
     ledger.create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py", "src/../auth/login.py"])
     # Stored changed_paths == ['security/policy.py', 'auth/login.py'], yet protected == False!
     ledger.record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)  # SUCCEEDS; MUST raise LedgerError
     ```

5. **Boolean `tier` values (`True`/`False`) are accepted instead of rejected (SPEC §2)**
   - **Evidence:** [policy.py](file:///tmp/repo/policy.py#L9-L13).
   - **Defect:** `validate_tier()` checks `not isinstance(tier, int) or tier not in (0, 1, 2)` without excluding `bool`. Because `bool` subclasses `int` in Python, `tier=True` is accepted as `tier=1` and `tier=False` is silently accepted as `tier=0` (`self_audit=True`).
   - **Minimal counterexample:**
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "claude", "Approved", tier=True, independent_session=True)  # returns tier=1; MUST raise LedgerError
     ledger.create_request("rev-2", SHA_B, "claude")
     ledger.record_review("rev-2", "claude", "Approved", tier=False)  # returns tier=0, self_audit=True; MUST raise LedgerError
     ```

6. **Recording `PendingUnverified` clears `reopen_pending` and resets `revision_rounds` to `0`, bypassing single-reopen rule (SPEC §3)**
   - **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L143-L152).
   - **Defect:** The `else:` branch of `if status == "NeedsRevision":` runs for `status == "PendingUnverified"` as well as `"Approved"`, resetting `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`. After `reopen_once`, recording a `PendingUnverified` review and superseding it grants two fresh `NeedsRevision` rounds instead of re-escalating on the next rejection.
   - **Minimal counterexample:**
     ```python
     for i in (1, 2):
         ledger.create_request(f"rev-{i}", SHA_A, "claude")
         ledger.record_review(f"rev-{i}", "codex", "NeedsRevision")
     ledger.resolve_escalation(SHA_A, "reopen_once", "one last chance")
     ledger.create_request("rev-3", SHA_A, "claude")
     ledger.record_review("rev-3", "codex", "PendingUnverified", required_unverified=["U1"])
     ledger.create_request("rev-4", SHA_A, "claude")
     rec = ledger.record_review("rev-4", "codex", "NeedsRevision")  # status=='NeedsRevision', revision_rounds==1 (MUST escalate)
     ledger.create_request("rev-5", SHA_A, "claude")                # SUCCEEDS; MUST raise LedgerError
     ```

7. **`resolve_unverified` accepts superseded `review_id` and `EscalationRequired` commits, and bypasses `check_push` in memory (SPEC §6)**
   - **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L226-L241).
   - **Defect:** `_apply_resolve_one()` (used by both `resolve_unverified` and `record_batch`) never verifies `cstate.get("active_request_id") == rid` and never checks `cstate.get("escalated")`.
     - Resolving the last item on a superseded `PendingUnverified` review mutates it to `Approved` and calls `self.index.on_record_updated(sha, rec)`, immediately poisoning `_approved_cache[sha]` so `check_push` passes in memory while `check_merge` rejects the active `NeedsRevision`/`Pending` review.
     - Resolving items on an `EscalationRequired` commit strips `required_unverified` while escalated (also altering a subsequent `accept_current` from `PendingUnverified` to `Approved`).
   - **Minimal counterexample:**
     ```python
     # (a) Superseded review + immediate in-memory check_push bypass:
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1"])
     ledger.create_request("rev-2", SHA_A, "claude")
     ledger.record_review("rev-2", "codex", "NeedsRevision")
     ledger.resolve_unverified("rev-1", "U1", "stale")  # SUCCEEDS; MUST raise LedgerError
     ledger.check_merge(SHA_A)  # (False, 'Active review rev-2 is NeedsRevision')
     ledger.check_push(SHA_A)   # (True, 'Push allowed by rev-1')  <-- VIOLATION

     # (b) Escalated commit:
     ledger.create_request("rev-3", SHA_B, "claude")
     ledger.record_review("rev-3", "codex", "Approved", required_unverified=["U1"])
     ledger.escalate("rev-3", "hold")
     ledger.resolve_unverified("rev-3", "U1", "cleared while escalated")  # SUCCEEDS; MUST raise LedgerError
     ```

8. **Ambiguous short-SHA prefix silently resolves to the first matching commit (SPEC §6)**
   - **Evidence:** [index.py](file:///tmp/repo/index.py#L37-L45).
   - **Defect:** `CommitIndex.resolve_commit_sha()` returns on the first `sha.startswith(ref)` match instead of collecting all matches and raising `LedgerError` when more than one known commit matches. This affects `check_merge`, `check_push`, `resolve_escalation`, and `amend`.
   - **Minimal counterexample:**
     ```python
     ledger.create_request("rev-1", "aaaaaaa1" + "0"*32, "claude")
     ledger.record_review("rev-1", "codex", "Approved")
     ledger.create_request("rev-2", "aaaaaaa2" + "0"*32, "claude")
     ledger.record_review("rev-2", "codex", "NeedsRevision")
     ledger.check_merge("aaaaaaa")  # (True, 'Merge allowed by rev-1'); MUST raise LedgerError
     ledger.check_push("aaaaaaa")   # (True, 'Push allowed by rev-1');  MUST raise LedgerError
     ```

9. **Bare string `required_unverified` splits into single characters instead of raising `LedgerError` (SPEC §6)**
   - **Evidence:** [models.py](file:///tmp/repo/models.py#L50-L63).
   - **Defect:** `normalize_unverified()` iterates over `items` without verifying `isinstance(items, (list, tuple))`. Passing `"U1"` silently stores `["U", "1"]`; passing a `set` or `dict` is also accepted contrary to "MUST be a list/tuple of non-empty strings".
   - **Minimal counterexample:**
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     rec = ledger.record_review("rev-1", "codex", "Approved", required_unverified="U1")
     # rec["required_unverified"] == ['U', '1']; MUST raise LedgerError
     ```

## Majors

1. **`_strip_transient()` silently drops persisted requests/records whose `review_id` starts with `"_"`**
   - **Evidence:** [storage.py](file:///tmp/repo/storage.py#L32-L38), [storage.py](file:///tmp/repo/storage.py#L64), [ledger.py](file:///tmp/repo/ledger.py#L68).
   - **Defect:** `_strip_transient()` recursively strips *every* dict key starting with `"_"`, including entries in `state["requests"]` and `state["records"]` keyed by user-supplied `review_id`. On reload, `commits[sha]["active_request_id"]` holds a dangling `"_..."` ID: the approval disappears and a subsequent `create_request(..., sha, ...)` crashes with `KeyError` at [ledger.py](file:///tmp/repo/ledger.py#L68).
   - **Minimal counterexample:**
     ```python
     ledger.create_request("_rev1", SHA_A, "claude")
     ledger.record_review("_rev1", "codex", "Approved")
     reloaded = ReviewLedger(db_path)
     reloaded.check_merge(SHA_A)  # (False, 'Active review request is Pending'); requests == {}
     reloaded.create_request("rev-2", SHA_A, "claude")  # raises KeyError: '_rev1'
     ```

2. **`escalate()` accepts stale/superseded `review_id` and `amend()` does not check `old_cstate["escalated"]`**
   - **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L254-L275), [ledger.py](file:///tmp/repo/ledger.py#L327-L331), [policy.py](file:///tmp/repo/policy.py#L60-L78).
   - **Defect:** `escalate()` does not reject a non-active `review_id`. Calling `escalate` on a superseded review sets `cstate["escalated"] = True` and mutates the historical record while leaving the active review's status `"Approved"`. Because `amend()` never checks `old_cstate["escalated"]`, it can then carry that `"Approved"` review onto a new un-escalated commit, bypassing the escalation block.
   - **Minimal counterexample:**
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "codex", "NeedsRevision")
     ledger.create_request("rev-2", SHA_A, "claude")
     ledger.record_review("rev-2", "codex", "Approved")
     ledger.escalate("rev-1", "stale escalate")  # succeeds; SHA_A is now EscalationRequired
     ledger.check_merge(SHA_A)                   # (False, 'Commit is in EscalationRequired')
     ledger.amend(SHA_A, SHA_B, "carry", verified_cmd_ok=True)  # SUCCEEDS; SHA_B is Approved!
     ```

3. **Multiple invalid-input paths raise raw `AttributeError`/`TypeError`/`OSError` instead of `LedgerError` (SPEC §1)**
   - **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L55-L56), [ledger.py](file:///tmp/repo/ledger.py#L100), [policy.py](file:///tmp/repo/policy.py#L21), [models.py](file:///tmp/repo/models.py#L42-L63), [storage.py](file:///tmp/repo/storage.py#L63-L65).
   - **Defect:** SPEC §1 requires every invariant violation to raise `LedgerError(ValueError)`. However:
     - `create_request(..., changed_paths=[123])` raises `AttributeError` in `is_protected_change()` before `normalize_changed_paths()` runs.
     - `create_request(..., changed_paths=123)` raises `TypeError` in `list(changed_paths)`.
     - `record_review(..., required_unverified=123)` raises `TypeError` in `normalize_unverified()`.
     - `record_review(..., verdict=[])` raises `TypeError: unhashable type` on `verdict not in VALID_VERDICTS`.
     - `JsonStore.save()` calls `mkdir()` and `tempfile.mkstemp()` outside its `try ... except OSError` block, leaking raw `OSError`.

## Minors

1. **`normalize_sha()` does not cap length at 40 hex characters:** [models.py](file:///tmp/repo/models.py#L24-L30) only checks `len(cleaned) < 7`, accepting arbitrary >40-char hex strings.
2. **Shallow `history` list mutation before `store.save()`:** [ledger.py](file:///tmp/repo/ledger.py#L81) and [ledger.py](file:///tmp/repo/ledger.py#L371) append to `cstate["history"]` (shared with `snap` due to shallow `clone_state()`), so a `store.save()` failure leaves a phantom `review_id` in `cstate["history"]`.
3. **`amend()` overwrites `active_request_id` on `new_commit_sha` without superseding an existing `Pending` request, and uses a 12-char SHA prefix in `new_rid`:** [ledger.py](file:///tmp/repo/ledger.py#L335-L372) leaves any prior `Pending` request on `new_commit_sha` in status `"Pending"`, and `f"{old_rid}@amend:{new_sha[:12]}"` collides if amending to two distinct target commits sharing the first 12 hex characters.
4. **Escalating a `Pending` request then calling `reopen_once` leaves stale `"EscalationRequired"` request status:** [ledger.py](file:///tmp/repo/ledger.py#L68), [ledger.py](file:///tmp/repo/ledger.py#L266), [ledger.py](file:///tmp/repo/ledger.py#L290-L294) leave the old request in `"EscalationRequired"` instead of `"Superseded"` when a new request is created after `reopen_once`.
5. **Baseline test suite coverage gaps:** [test_ledger.py](file:///tmp/repo/test_ledger.py#L17-L183) passes all 20 tests while missing test cases for every reload, batch-resolve rollback, normalized protected path, boolean tier, `PendingUnverified`-after-reopen, bare-string `required_unverified`, stale/escalated `resolve_unverified`, and ambiguous short-SHA requirement in `SPEC.md`.

## Required-Unverified

- **`resolve_unverified` clearing `reopen_pending`/`revision_rounds` on transition to `Approved`:** [SPEC.md](file:///tmp/repo/SPEC.md#L29) specifies that *recording* `PendingUnverified` must not clear the reopen restriction or reset `revision_rounds`, but does not explicitly state whether subsequently clearing the last unverified item via `resolve_unverified` (transitioning the reopened review to `Approved`) should then reset `reopen_pending`/`revision_rounds` to `0`.
- **SHA length required by `create_request` and `amend`:** [SPEC.md](file:///tmp/repo/SPEC.md#L49) specifies full 40-char SHA or `>= 7`-char prefix for `check_merge`/`check_push`, but does not explicitly state whether `create_request(..., commit_sha, ...)` and `amend(..., new_commit_sha, ...)` must require a full 40-char SHA (note: allowing short SHAs to be stored in `commits` can create exact-match vs. prefix ambiguity with `CommitIndex.resolve_commit_sha()` at [index.py](file:///tmp/repo/index.py#L40-L41)).
- **Multiple non-chained amends from the same source commit:** [SPEC.md](file:///tmp/repo/SPEC.md#L37) states "At most 1 amend per approved review (`amend_depth <= 1`): attempting a chained amend on `new_commit_sha` MUST raise `LedgerError`." It is unverified whether amending the *same* `old_commit_sha` separately to two different target commits `SHA_B` and `SHA_C` (fan-out, both depth 1) is intended to be allowed or forbidden.

## Notes

- **Scope discipline (SPEC §7 Non-Goals):** Multi-process/distributed file locking, SQLite/Postgres storage backends, cryptographic signing, tamper-proof audit logs, and multi-user RBAC/OAuth were intentionally excluded per [SPEC.md](file:///tmp/repo/SPEC.md#L53-L57).
- **Verification:** All baseline tests (`python3 -m unittest test_ledger.py`, 20/20 passing) and all minimal counterexamples above were executed against the repository in read-only mode using temporary files; no repository files were modified.

Verdict: NEEDS_REVISION

