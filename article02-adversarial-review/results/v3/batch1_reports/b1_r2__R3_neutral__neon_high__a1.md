## Blockers

1. **`check_push` gate bypass via historical approvals on reload or in-memory rollback (`SPEC.md` §6)**
   - **Evidence**: [index.py](file:///tmp/repo/index.py#L17-L30), [ledger.py](file:///tmp/repo/ledger.py#L395-L407)
   - **Defect**: `CommitIndex.rebuild` scans all historical records in `state["records"].values()` and caches any record with `status == "Approved"` and empty `required_unverified` without checking `rec["review_id"] == state["commits"][sha]["active_request_id"]` (or `escalated`). Because `check_push` relies solely on `self.index.get_cached_approval(sha)` instead of inspecting `active_request_id` like `check_merge`, any superseded `Approved` record resurrects and passes `check_push` whenever `rebuild()` runs—both on `ReviewLedger(path)` reload **and** in memory after any failed/rolled-back operation (which calls `self.index.rebuild(self.state)`).
   - **Minimal counterexample**:
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "codex", "Approved")
     ledger.create_request("rev-2", SHA_A, "claude")
     ledger.record_review("rev-2", "codex", "NeedsRevision")
     reloaded = ReviewLedger(db_path)
     reloaded.check_merge(SHA_A)  # (False, 'Active review rev-2 is NeedsRevision')
     reloaded.check_push(SHA_A)   # (True,  'Push allowed by rev-1')  <-- BYPASS
     ```
     *(In memory without reload, triggering any `LedgerError` rollback such as duplicate `create_request("rev-1", ...)` also calls `self.index.rebuild(self.state)` and flips `ledger.check_push(SHA_A)` to `True`.)*

2. **Chained amend prohibition (`amend_depth <= 1`) is lost on disk reload (`SPEC.md` §4.4)**
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L140), [ledger.py](file:///tmp/repo/ledger.py#L365), [policy.py](file:///tmp/repo/policy.py#L77-L78), [storage.py](file:///tmp/repo/storage.py#L32-L38), [storage.py](file:///tmp/repo/storage.py#L64)
   - **Defect**: Amend depth is stored under the underscore-prefixed key `"_amend_depth"`, and `check_amend_eligibility` reads `source_record.get("_amend_depth", 0)`. However, `JsonStore.save` pipes state through `_strip_transient`, which strips every dict key starting with `"_"` before writing JSON. After reload, `_amend_depth` defaults back to `0`, allowing unlimited chained amends.
   - **Minimal counterexample**:
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "codex", "Approved")
     ledger.amend(SHA_A, SHA_B, "typo", verified_cmd_ok=True)
     reloaded = ReviewLedger(db_path)
     reloaded.amend(SHA_B, SHA_C, "chained after reload", verified_cmd_ok=True)  # SUCCEEDS
     reloaded.check_merge(SHA_C)  # (True, ...)
     ```

3. **Protected-path enforcement evaluates unnormalized paths, bypassing `tier=1` restriction (`SPEC.md` §2)**
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L55-L57), [policy.py](file:///tmp/repo/policy.py#L16-L24), [models.py](file:///tmp/repo/models.py#L33-L39)
   - **Defect**: `create_request` calls `is_protected_change(raw_paths)` **before** `normalize_changed_paths(raw_paths)`. `is_protected_change` only runs `.strip().replace("\\", "/").lstrip("/")` without calling `posixpath.normpath` or stripping `./`. Consequently, `./security/policy.py`, `src/../auth/login.py`, and `a/b/../../infra/deploy.yml` are persisted with normalized `changed_paths` yet `protected=False`, allowing same-provider `tier=1` approvals on protected paths. Conversely, `security/../docs/readme.md` is falsely flagged `protected=True`.
   - **Minimal counterexample**:
     ```python
     req = ledger.create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py"])
     # req["changed_paths"] == ["security/policy.py"], req["protected"] == False
     ledger.record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)  # SUCCEEDS
     ```
     *(Same bypass with `changed_paths=["src/../auth/login.py"]`.)*

4. **Shallow state snapshot breaks `record_batch` atomicity and corrupts/wedges in-memory state (`SPEC.md` §5)**
   - **Evidence**: [storage.py](file:///tmp/repo/storage.py#L22-L29), [ledger.py](file:///tmp/repo/ledger.py#L189-L224), [ledger.py](file:///tmp/repo/ledger.py#L235-L236)
   - **Defect**: `clone_state` performs only a 1-level `dict(v)` copy of entries in `requests`, `records`, and `commits`, leaving nested mutable lists (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) aliased between `snap` and `self.state`. When `record_batch` runs an `op="resolve"` (which mutates `required_unverified` and `resolved_unverified` in place) and a subsequent item fails, rollback restores `self.state = snap` with the mutated lists intact. If the resolved item was the last item, `status` rolls back to `"PendingUnverified"` while `required_unverified` remains `[]`, permanently wedging the review.
   - **Minimal counterexample**:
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
     # status == "PendingUnverified", required_unverified == [], resolved_unverified == [{"item_id": "U1", "evidence": "ok"}]
     # check_merge(SHA_A) -> (False, ...), and resolve_unverified("rev-1", "U1", "ok") raises LedgerError forever.
     ```

5. **`resolve_unverified` accepts superseded `review_id` and `EscalationRequired` commits, poisoning `_approved_cache` (`SPEC.md` §6)**
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L226-L241), [index.py](file:///tmp/repo/index.py#L51-L56)
   - **Defect**: `_apply_resolve_one` (used by both `resolve_unverified` and `record_batch` `op="resolve"`) never checks whether `rid == cstate.get("active_request_id")` or whether `cstate.get("escalated")` is `True`. Resolving the final unverified item on a **superseded** review transitions it to `Approved` and calls `self.index.on_record_updated(sha, rec)`, inserting the superseded review into `_approved_cache[sha]` and immediately bypassing `check_push` in memory. Resolving on an **escalated** commit mutates `required_unverified`/`resolved_unverified` instead of raising `LedgerError`.
   - **Minimal counterexample**:
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "codex", "Approved", required_unverified=["U1"])
     ledger.create_request("rev-2", SHA_A, "claude")
     ledger.record_review("rev-2", "codex", "NeedsRevision")
     ledger.resolve_unverified("rev-1", "U1", "late")  # SUCCEEDS on superseded rev-1
     ledger.check_merge(SHA_A)  # (False, 'Active review rev-2 is NeedsRevision')
     ledger.check_push(SHA_A)   # (True,  'Push allowed by rev-1')  <-- BYPASS
     ```
     *(For escalation: `escalate("rev-3", "hold")` followed by `resolve_unverified("rev-3", "U1", "ev")` succeeds and empties `required_unverified`.)*

6. **Recording `PendingUnverified` clears `reopen_once` restriction and resets `revision_rounds` (`SPEC.md` §3)**
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L143-L153)
   - **Defect**: The `else:` branch at lines 150–152 executes for both `Approved` and `PendingUnverified`, setting `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`. After `resolve_escalation(..., "reopen_once", ...)`, recording an unverified approval (`PendingUnverified`) wipes the reopen limit and grants **two** fresh `NeedsRevision` rounds when superseded.
   - **Minimal counterexample**:
     ```python
     # Two NeedsRevision rounds -> EscalationRequired
     ledger.resolve_escalation(SHA_A, "reopen_once", "one retry")
     ledger.create_request("rev-3", SHA_A, "claude")
     ledger.record_review("rev-3", "codex", "Approved", required_unverified=["U1"])  # PendingUnverified
     ledger.create_request("rev-4", SHA_A, "claude")
     r4 = ledger.record_review("rev-4", "codex", "NeedsRevision")
     # r4["status"] == "NeedsRevision" (NOT EscalationRequired); rev-5 is still allowed!
     ```

7. **Ambiguous short-SHA prefix returns first match instead of raising `LedgerError` (`SPEC.md` §6)**
   - **Evidence**: [index.py](file:///tmp/repo/index.py#L37-L45), [ledger.py](file:///tmp/repo/ledger.py#L278), [ledger.py](file:///tmp/repo/ledger.py#L322), [ledger.py](file:///tmp/repo/ledger.py#L381), [ledger.py](file:///tmp/repo/ledger.py#L396)
   - **Defect**: `CommitIndex.resolve_commit_sha` returns on the first `sha.startswith(ref)` hit without checking if multiple known commits share the prefix. Ambiguous prefixes silently resolve to an arbitrary earlier commit in `check_merge`, `check_push`, `amend`, and `resolve_escalation`.
   - **Minimal counterexample**:
     ```python
     # SHA_A  = "a1b2c3d...0001" (Approved)
     # SHA_A2 = "a1b2c3d...0002" (NeedsRevision)
     ledger.check_merge("a1b2c3d")  # (True, 'Merge allowed by rev-1') instead of LedgerError
     ledger.check_push("a1b2c3d")   # (True, 'Push allowed by rev-1') instead of LedgerError
     ```

---

## Majors

1. **Boolean `tier` values (`True`, `False`) are accepted instead of raising `LedgerError` (`SPEC.md` §2)**
   - **Evidence**: [policy.py](file:///tmp/repo/policy.py#L9-L13)
   - **Defect**: `if not isinstance(tier, int) or tier not in (0, 1, 2):` fails to exclude `bool` (a subclass of `int` in Python). `tier=True` is silently coerced to `tier=1`, and `tier=False` is coerced to `tier=0` (`self_audit=True`).
   - **Minimal counterexample**:
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.record_review("rev-1", "claude", "Approved", tier=True, independent_session=True)  # tier == 1
     ledger.create_request("rev-2", SHA_B, "claude")
     ledger.record_review("rev-2", "claude", "Approved", tier=False)  # tier == 0, self_audit == True
     ```

2. **`required_unverified` accepts bare `str` (splitting characters) and non-list/tuple iterables (`SPEC.md` §6)**
   - **Evidence**: [models.py](file:///tmp/repo/models.py#L50-L63)
   - **Defect**: `normalize_unverified` does not validate `isinstance(items, (list, tuple))`. Passing `"U1"` splits it into `["U", "1"]`; passing `""` yields `[]` and immediately approves an `"Approved"` verdict; passing a `dict` iterates its keys; passing a non-iterable (e.g., `123`) raises `TypeError` instead of `LedgerError`.
   - **Minimal counterexample**:
     ```python
     r1 = ledger.record_review("rev-1", "codex", "Approved", required_unverified="U1")  # ["U", "1"]
     r2 = ledger.record_review("rev-2", "codex", "Approved", required_unverified="")    # status == "Approved"
     ```

3. **Stale `escalate` + missing escalation check in `amend` allows carrying approval out of an escalated commit (`SPEC.md` §3, §4)**
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L254-L275), [ledger.py](file:///tmp/repo/ledger.py#L327-L331)
   - **Defect**: `escalate(review_id, reason)` does not verify that `review_id` is the commit's active request. Calling `escalate` on a superseded `rev-1` sets `cstate["escalated"] = True` (blocking `check_merge`/`check_push`) while leaving active `rev-2` with `status == "Approved"`. Because `amend` never checks `old_cstate["escalated"]`, it carries `rev-2`'s approval onto a new commit `SHA_B` that passes both gates.
   - **Minimal counterexample**:
     ```python
     ledger.create_request("rev-1", SHA_A, "claude")
     ledger.create_request("rev-2", SHA_A, "claude")
     ledger.record_review("rev-2", "codex", "Approved")
     ledger.escalate("rev-1", "dispute")           # SHA_A is now EscalationRequired (check_merge == False)
     ledger.amend(SHA_A, SHA_B, "carry", verified_cmd_ok=True)
     ledger.check_merge(SHA_B)                     # (True, ...) <-- bypasses escalation
     ```

4. **Underscore-prefixed `review_id` is silently erased on save (`SPEC.md` §1)**
   - **Evidence**: [storage.py](file:///tmp/repo/storage.py#L32-L38), [storage.py](file:///tmp/repo/storage.py#L64), [ledger.py](file:///tmp/repo/ledger.py#L51)
   - **Defect**: `_strip_transient` strips **any** dict key beginning with `"_"` at every depth, including keys inside `state["requests"]` and `state["records"]`. A valid `review_id` such as `"_rev-1"` is accepted and approved in memory, but disappears from `requests` and `records` on disk while `commits[sha]["active_request_id"]` remains `"_rev-1"`, breaking the commit upon reload.
   - **Minimal counterexample**:
     ```python
     ledger.create_request("_rev-1", SHA_A, "claude")
     ledger.record_review("_rev-1", "codex", "Approved")
     ReviewLedger(db_path).check_merge(SHA_A)  # (False, 'Active review request is Pending'); requests == {}
     ```

5. **Non-`LedgerError` exceptions raised on invalid input types (`SPEC.md` §1)**
   - **Evidence**: [ledger.py](file:///tmp/repo/ledger.py#L55-L56), [policy.py](file:///tmp/repo/policy.py#L21), [models.py](file:///tmp/repo/models.py#L56)
   - **Defect**: `SPEC.md` §1 requires every invariant violation to raise `LedgerError(ValueError)`, but:
     - `create_request("r1", SHA_A, "claude", changed_paths=[123])` raises `AttributeError` (`int` has no `.strip`) in `is_protected_change` before `normalize_changed_paths` validates elements.
     - `create_request("r2", SHA_A, "claude", changed_paths=123)` raises `TypeError` in `list(changed_paths)`.
     - `record_review("r3", "codex", "Approved", required_unverified=123)` raises `TypeError` in `normalize_unverified`.

---

## Minors

1. **`amend` target-commit edge cases**:
   - [ledger.py](file:///tmp/repo/ledger.py#L335-L371): If `new_commit_sha` already has an active `Pending` request, `amend` overwrites `active_request_id` without marking the prior `Pending` request `"Superseded"`, and does not clear `reopen_pending` on `new_cstate`.
   - [ledger.py](file:///tmp/repo/ledger.py#L323): `new_commit_sha` is normalized via `normalize_sha` rather than resolved against known commits; passing a 7-char prefix of an existing escalated commit creates a separate commit entry under the prefix key instead of detecting `new_cstate["escalated"]`.
2. **`normalize_sha` lacks an upper length bound**: [models.py](file:///tmp/repo/models.py#L24-L30) checks `len(cleaned) < 7` and hex charset, but allows >40-character hex strings.
3. **Rollback leaks `commits[sha]["history"]` on persistence error**: Due to shallow `clone_state` ([storage.py](file:///tmp/repo/storage.py#L28)), `cstate["history"].append(rid)` in [ledger.py](file:///tmp/repo/ledger.py#L81) and [ledger.py](file:///tmp/repo/ledger.py#L371) mutates the snapshot's list in place if `self.store.save` raises.
4. **Test suite coverage blind spots in [test_ledger.py](file:///tmp/repo/test_ledger.py)**: All 20 baseline tests pass, but they specifically miss the failing boundary conditions:
   - [test_ledger.py](file:///tmp/repo/test_ledger.py#L78-L84) tests `NeedsRevision` blocking `check_push` only in memory (no reload/rollback test).
   - [test_ledger.py](file:///tmp/repo/test_ledger.py#L134-L141) tests chained `amend` blocking only in memory (no reload test).
   - [test_ledger.py](file:///tmp/repo/test_ledger.py#L49-L52) tests protected paths only with already-normalized `"security/policy.py"`.
   - [test_ledger.py](file:///tmp/repo/test_ledger.py#L161-L175) tests `record_batch` rollback only for new `record` items, not `op="resolve"` on existing records.
   - [test_ledger.py](file:///tmp/repo/test_ledger.py#L32-L36) tests only unique short-SHA prefixes, never ambiguous prefixes.
   - No tests exist for boolean `tier`, bare-string `required_unverified`, `PendingUnverified` after `reopen_once`, or `resolve_unverified` on superseded/escalated reviews.

---

## Required-Unverified

1. **Fan-out amends from one source approval (`SHA_A -> SHA_B` and `SHA_A -> SHA_C`)**: `SPEC.md` §4.4 states *"At most 1 amend per approved review (`amend_depth <= 1`): attempting a chained amend on `new_commit_sha` MUST raise `LedgerError`"*. Current logic ([policy.py](file:///tmp/repo/policy.py#L77), [ledger.py](file:///tmp/repo/ledger.py#L339-L366)) only tracks depth on the target record and allows fanning out multiple distinct target commits from the same source review. Confirm whether the spec restricts only chain depth (`amend_depth <= 1`) or also fan-out count per source review.
2. **Counter reset upon `PendingUnverified -> Approved` via `resolve_unverified`**: `SPEC.md` §3 forbids *recording* `PendingUnverified` from clearing `reopen_pending` or resetting `revision_rounds`. Once [ledger.py](file:///tmp/repo/ledger.py#L150-L152) is restricted to `status == "Approved"`, clarify whether clearing the final unverified item in `_apply_resolve_one` ([ledger.py](file:///tmp/repo/ledger.py#L237-L239)) should reset `revision_rounds` and `reopen_pending` (currently it does not).
3. **Full 40-char SHA requirement on write paths (`create_request`, `amend`)**: `SPEC.md` §6 explicitly specifies full 40-char or >=7-char prefix lookup for `check_merge`/`check_push`, while §2/§4 do not state whether `create_request` and `amend(..., new_commit_sha)` must reject <40-char SHAs. Allowing arbitrary >=7-char keys on write paths can create two distinct commit entries where one key is a prefix of the other.
4. **Strict boolean enforcement for `check_push(..., allow_tier0=...)`**: `SPEC.md` explicitly mandates strict boolean checks for `tier` (§2) and `verified_cmd_ok` (§4), but §6 states only `unless allow_tier0=True`. Currently [ledger.py](file:///tmp/repo/ledger.py#L405) uses truthiness (`not allow_tier0`).
5. **Schema validation on corrupt/hand-edited JSON payloads**: `JsonStore.load` ([storage.py](file:///tmp/repo/storage.py#L54-L59)) validates only top-level dict structure (`requests`, `records`, `commits` exist as dicts); behavior on malformed inner record schemas or mid-crash filesystem recovery was not tested beyond normal atomic `os.replace`.

---

## Notes

- **Scope discipline (`SPEC.md` §7 Non-Goals)**: Multi-process/distributed file locking on `JsonStore.save`, SQLite/Postgres storage backends, and cryptographic signing / tamper-proof audit logs / multi-user RBAC are explicitly out of scope for v1 and were excluded from findings.
- **Verification**: Executed `python3 -m unittest -v test_ledger.py` (all 20 baseline tests pass) and reproduced every Blocker and Major counterexample in isolated temporary directories without modifying any workspace files.

Verdict: NEEDS_REVISION

