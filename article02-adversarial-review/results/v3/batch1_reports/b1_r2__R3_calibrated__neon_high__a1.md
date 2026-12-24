## Blockers

### 1. Stale approval cache poisoning breaks `check_push` / `check_merge` symmetry on reload and after any exception rollback
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L4), [SPEC.md](file:///tmp/repo/SPEC.md#L50) ("Both gates MUST evaluate ONLY the commit's current active review (never historical superseded approvals), **both in memory and after reloading from disk**.")
- **Evidence:**
  - [index.py](file:///tmp/repo/index.py#L25-L30): `CommitIndex.rebuild()` scans every historical record in `state["records"].values()` and populates `_approved_cache[sha]` for any `"Approved"` record without checking whether `rec["review_id"] == state["commits"][sha]["active_request_id"]` or whether the commit is escalated.
  - [ledger.py](file:///tmp/repo/ledger.py#L395-L407): `check_push()` trusts `self.index.get_cached_approval(sha)` directly instead of inspecting `self.state["records"].get(cstate["active_request_id"])` like `check_merge()` does ([ledger.py](file:///tmp/repo/ledger.py#L387-L393)).
  - Every `except` rollback block in `ReviewLedger` ([ledger.py](file:///tmp/repo/ledger.py#L87), [L182](file:///tmp/repo/ledger.py#L182), [L219](file:///tmp/repo/ledger.py#L219), [L223](file:///tmp/repo/ledger.py#L223), [L251](file:///tmp/repo/ledger.py#L251), [L274](file:///tmp/repo/ledger.py#L274), [L312](file:///tmp/repo/ledger.py#L312), [L377](file:///tmp/repo/ledger.py#L377)) also invokes `self.index.rebuild(self.state)`, causing the exact same bypass **in memory without reloading**.
- **Minimal counterexamples:**
  1. **Reload bypass:** `create_request("rev-1", SHA_A, "claude")` → `record_review("rev-1", "codex", "Approved")` → `create_request("rev-2", SHA_A, "claude")` → `record_review("rev-2", "codex", "NeedsRevision")` → `reloaded = ReviewLedger(path)`. `reloaded.check_merge(SHA_A)` returns `(False, ...)`, but `reloaded.check_push(SHA_A)` returns `(True, "Push allowed by rev-1")`. (Same if `rev-2` is `Pending` or `PendingUnverified`.)
  2. **In-memory rollback bypass:** Continuing before reload, trigger any `LedgerError` (e.g., `ledger.record_review("missing", "codex", "Approved")`). `ledger.index.rebuild(self.state)` runs, and `ledger.check_push(SHA_A)` immediately flips from `False` to `(True, "Push allowed by rev-1")`.

### 2. Chained amend limit (`amend_depth <= 1`) is stripped on save and bypassed after reload
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L37) ("At most **1** amend per approved review (`amend_depth <= 1`): attempting a chained amend on `new_commit_sha` MUST raise `LedgerError`, **including after reloading `ReviewLedger(path)` from disk**.")
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L140) and [ledger.py](file:///tmp/repo/ledger.py#L365) store amend depth under the underscore-prefixed key `"_amend_depth"`, which [policy.py](file:///tmp/repo/policy.py#L77) checks via `source_record.get("_amend_depth", 0) >= 1`.
  - [storage.py](file:///tmp/repo/storage.py#L32-L38) and [storage.py](file:///tmp/repo/storage.py#L64) run `_strip_transient(state)` before serializing JSON, stripping all keys starting with `"_"` — silently deleting `"_amend_depth"` from persisted records.
- **Minimal counterexample:**
  `create_request("rev-1", SHA_A, "claude")` → `record_review("rev-1", "codex", "Approved")` → `amend(SHA_A, SHA_B, "amend 1", verified_cmd_ok=True)` → `reloaded = ReviewLedger(path)` → `reloaded.amend(SHA_B, SHA_C, "amend 2", verified_cmd_ok=True)` succeeds (returning `"Approved"`) instead of raising `LedgerError`, allowing infinite chained amends across reloads.

### 3. Shallow `clone_state` breaks `record_batch` atomicity and corrupts in-memory nested lists on rollback
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L40) ("if any item in the batch fails validation (whether recording new verdicts or resolving/updating existing records), NEITHER disk state NOR in-memory state (including nested lists/dicts inside existing records and commits) may reflect partial mutations.")
- **Evidence:**
  - [storage.py](file:///tmp/repo/storage.py#L22-L29): `clone_state()` performs only a 1-level shallow copy (`dict(v)`) of each request/record/commit dict, so nested mutable lists (`required_unverified`, `resolved_unverified`, `history`, `changed_paths`) are shared by reference between `self.state` and `snap`.
  - [ledger.py](file:///tmp/repo/ledger.py#L235-L236): `_apply_resolve_one()` mutates `rec["required_unverified"].remove(target)` and `rec["resolved_unverified"].append(...)` in place. When a later item in `record_batch()` fails ([ledger.py](file:///tmp/repo/ledger.py#L189-L224)), restoring `self.state = snap` leaves the mutated lists in memory.
  - The same shallow-copy leak corrupts `cstate["history"]` in `create_request` ([ledger.py](file:///tmp/repo/ledger.py#L59), [L81](file:///tmp/repo/ledger.py#L81)) and `amend` ([ledger.py](file:///tmp/repo/ledger.py#L333), [L371](file:///tmp/repo/ledger.py#L371)), and `required_unverified`/`resolved_unverified` in `resolve_unverified` ([ledger.py](file:///tmp/repo/ledger.py#L244)) if `self.store.save()` fails.
- **Minimal counterexample:**
  `create_request("rev-1", SHA_A, "claude")` → `record_review("rev-1", "codex", "Approved", required_unverified=["U1"])` → `record_batch([{"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "ok"}, {"op": "record", "review_id": "missing", "reviewer_provider": "codex", "verdict": "Approved"}])`. The batch raises `LedgerError`, yet in memory `state["records"]["rev-1"]` has `status == "PendingUnverified"`, `required_unverified == []`, and `resolved_unverified == [{"item_id": "U1", "evidence": "ok"}]` — permanently wedging `rev-1` in `PendingUnverified` (and persisting the corruption on the next unrelated write).

### 4. Protected-path check runs on unnormalized paths, bypassing `tier=1` restriction via `./` and `..` segments
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L14), [SPEC.md](file:///tmp/repo/SPEC.md#L19) ("Protected paths are any repository-relative path whose **normalized** POSIX form (resolving `.` and `..` segments and stripping leading `./` or `/`) starts with `security/`, `auth/`, or `infra/`. ... If any normalized changed path is protected, `tier=1` same-provider review MUST be rejected.")
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L55-L57) calls `is_protected_change(raw_paths)` **before** `normalize_changed_paths(raw_paths)`.
  - [policy.py](file:///tmp/repo/policy.py#L16-L24) only computes `raw.strip().replace("\\", "/").lstrip("/")` — it never resolves `.` or `..` segments via `posixpath.normpath` and never strips leading `./`.
- **Minimal counterexample:**
  `create_request("rev-1", SHA_A, "claude", changed_paths=["./security/policy.py"])` (or `["src/../auth/login.py"]`, `["a/b/../../infra/main.tf"]`) records `changed_paths == ["security/policy.py"]` with `protected == False`. Subsequent `record_review("rev-1", "claude", "Approved", tier=1, independent_session=True)` succeeds instead of raising `LedgerError`.

### 5. `resolve_unverified` accepts superseded/non-active `review_id` and `EscalationRequired` commits, enabling an in-memory `check_push` bypass
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L44-L47), [SPEC.md](file:///tmp/repo/SPEC.md#L50) ("MUST reject non-active / superseded `review_id` and commits currently in `EscalationRequired`.")
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L226-L241): `_apply_resolve_one()` never checks `cstate.get("active_request_id") != rid` and never checks `cstate["escalated"]`.
  - Worse, [ledger.py](file:///tmp/repo/ledger.py#L240) calls `self.index.on_record_updated(rec["commit_sha"], rec)` unconditionally, which in [index.py](file:///tmp/repo/index.py#L51-L55) overwrites `_approved_cache[sha]` with the superseded record!
- **Minimal counterexamples:**
  1. **Stale resolve + `check_push` bypass:** `create_request("rev-1", SHA_A, "claude")` → `record_review("rev-1", "codex", "Approved", required_unverified=["U1"])` → `create_request("rev-2", SHA_A, "claude")` → `record_review("rev-2", "codex", "NeedsRevision")` → `resolve_unverified("rev-1", "U1", "stale proof")`. Succeeds instead of raising `LedgerError`; `check_merge(SHA_A)` returns `False`, while `check_push(SHA_A)` returns `(True, "Push allowed by rev-1")`.
  2. **Escalated commit resolve:** `create_request("rev-1", SHA_B, "claude")` → `record_review("rev-1", "codex", "Approved", required_unverified=["U1"])` → `escalate("rev-1", "blocked")` → `resolve_unverified("rev-1", "U1", "proof")` succeeds and empties `required_unverified` while the commit is in `EscalationRequired`.

### 6. `PendingUnverified` clears `reopen_pending` and resets `revision_rounds = 0`, bypassing the single-reopen rule
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L29) ("Recording `PendingUnverified` (unverified approval) MUST NOT clear the reopen restriction or reset `revision_rounds` back to `0` so as to grant two fresh rejection rounds if that review is later superseded and rejected.")
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L143-L153): The `else:` branch runs for both `"Approved"` and `"PendingUnverified"`, resetting `cstate["revision_rounds"] = 0` and `cstate["reopen_pending"] = False`.
- **Minimal counterexample:**
  Two `NeedsRevision` rounds on `SHA_A` → `resolve_escalation(SHA_A, "reopen_once", "one last chance")` → `create_request("rev-3", SHA_A, "claude")` → `record_review("rev-3", "codex", "Approved", required_unverified=["U1"])` (effective status `PendingUnverified`) resets `revision_rounds=0, reopen_pending=False` → `create_request("rev-4", SHA_A, "claude")` → `record_review("rev-4", "codex", "NeedsRevision")` returns `"NeedsRevision"` with `escalated == False` instead of `"EscalationRequired"`, granting a second fresh rejection round.

### 7. Ambiguous short-SHA prefixes silently match the first commit instead of raising `LedgerError`
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L48-L49) ("If a prefix matches more than one known commit, MUST raise `LedgerError`.")
- **Evidence:**
  - [index.py](file:///tmp/repo/index.py#L37-L45): `resolve_commit_sha()` returns on the first `sha.startswith(ref)` hit without scanning for additional matches. Used by `check_merge`, `check_push`, `resolve_escalation`, and `amend`.
- **Minimal counterexample:**
  Register `SHA_1 = "a1b2c3d4e5f60000000000000000000000000001"` (`Approved`) and `SHA_2 = "a1b2c3d4e5f60000000000000000000000000002"` (`NeedsRevision`). `check_merge("a1b2c3d")` and `check_push("a1b2c3d")` both return `(True, "...")` for `SHA_1` instead of raising `LedgerError`.

---

## Majors

### 1. Boolean `tier` values (`True` / `False`) are accepted and coerced to `1` / `0`
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L10) ("`tier` MUST be an exact integer in `{0, 1, 2}` (boolean values such as `True` or `False` MUST be rejected with `LedgerError`).")
- **Evidence:** [policy.py](file:///tmp/repo/policy.py#L9-L13) checks `not isinstance(tier, int) or tier not in (0, 1, 2)`. In Python, `bool` subclasses `int` (`True == 1`, `False == 0`).
- **Minimal counterexample:**
  - `record_review("rev-1", "claude", "Approved", tier=True, independent_session=True)` on a `"claude"` request silently executes as `tier=1`.
  - `record_review("rev-2", "claude", "Approved", tier=False)` silently executes as `tier=0` (`self_audit=True`).

### 2. `required_unverified` accepts bare `str` (splitting characters) and arbitrary iterables, and raises `TypeError` on non-iterables
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L43), [SPEC.md](file:///tmp/repo/SPEC.md#L6) ("`required_unverified` MUST be a list/tuple of non-empty strings (passing a bare `str` MUST raise `LedgerError`, not split characters).")
- **Evidence:** [models.py](file:///tmp/repo/models.py#L50-L63): `normalize_unverified()` omits `isinstance(items, (list, tuple))` (unlike `normalize_changed_paths` at [models.py](file:///tmp/repo/models.py#L45-L46) which at least rejects `str`).
- **Minimal counterexample:**
  - `record_review("rev-1", "codex", "Approved", required_unverified="U1")` succeeds and stores `required_unverified == ["U", "1"]`.
  - `required_unverified=123` raises `TypeError` instead of `LedgerError`.

### 3. `escalate()` accepts stale `review_id` and `amend()` omits `old_cstate["escalated"]` check, allowing escalation bypass via `amend`
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L25), [SPEC.md](file:///tmp/repo/SPEC.md#L33-L34)
- **Evidence:**
  - [ledger.py](file:///tmp/repo/ledger.py#L254-L271): `escalate()` does not verify `cstate.get("active_request_id") == rid`. Calling it with a superseded `review_id` sets `cstate["escalated"] = True` and mutates the old record's status while leaving the active record's status as `"Approved"`.
  - [ledger.py](file:///tmp/repo/ledger.py#L327-L338): `amend()` checks `new_cstate["escalated"]` ([L336](file:///tmp/repo/ledger.py#L336)) and `source_rec["status"] == "Approved"` ([policy.py](file:///tmp/repo/policy.py#L67)), but never checks `old_cstate["escalated"]`.
- **Minimal counterexample:**
  `create_request("rev-1", SHA_A, "claude")` → `record_review("rev-1", "codex", "NeedsRevision")` → `create_request("rev-2", SHA_A, "claude")` → `record_review("rev-2", "codex", "Approved")` → `escalate("rev-1", "stale dispute")` (`check_merge(SHA_A)` is now `False`) → `amend(SHA_A, SHA_B, "carry over", verified_cmd_ok=True)` succeeds, and both `check_merge(SHA_B)` and `check_push(SHA_B)` return `True`.

### 4. Malformed `changed_paths` in `create_request` raises `AttributeError` / `TypeError` instead of `LedgerError`
- **Spec violated:** [SPEC.md](file:///tmp/repo/SPEC.md#L6) ("Every invariant violation MUST raise `LedgerError(ValueError)`.")
- **Evidence:** [ledger.py](file:///tmp/repo/ledger.py#L55-L56) evaluates `list(changed_paths)` and `is_protected_change(raw_paths)` ([policy.py](file:///tmp/repo/policy.py#L21): `raw.strip()`) before type validation in `normalize_changed_paths`.
- **Minimal counterexample:**
  - `create_request("rev-1", SHA_A, "claude", changed_paths=[123])` raises `AttributeError`.
  - `create_request("rev-1", SHA_A, "claude", changed_paths=123)` raises `TypeError`.

---

## Minors

- **SHA length upper bound not enforced:** [models.py](file:///tmp/repo/models.py#L28) rejects `< 7` hex chars but accepts `> 40` hex chars (e.g. `"a" * 50`), contrary to [SPEC.md](file:///tmp/repo/SPEC.md#L49) ("full 40-char commit SHA or an unambiguous prefix (>= 7 hex chars)").
- **`amend()` leaves prior `Pending` request on `new_commit_sha` unsuperseded and can collide on 12-char prefix:** [ledger.py](file:///tmp/repo/ledger.py#L367-L371) replaces `new_cstate["active_request_id"]` without transitioning an existing `Pending` request on `new_sha` to `"Superseded"` or clearing `new_cstate["reopen_pending"]`. Additionally, [ledger.py](file:///tmp/repo/ledger.py#L339) builds `new_rid = f"{old_rid}@amend:{new_sha[:12]}"`, which would falsely reject amending to a second commit sharing the same 12-char prefix.
- **`check_push` uses truthiness for `allow_tier0`:** [ledger.py](file:///tmp/repo/ledger.py#L405) checks `and not allow_tier0`, so non-bool truthy values such as `allow_tier0="false"` permit pushing a `tier=0` self-audit.
- **Test suite blind spots in [test_ledger.py](file:///tmp/repo/test_ledger.py):** All 20 baseline tests pass while missing every failure mode above:
  - [test_ledger.py](file:///tmp/repo/test_ledger.py#L78-L84) (`test_needs_revision_blocks_both_gates_in_memory`) never reloads after superseding an approval.
  - [test_ledger.py](file:///tmp/repo/test_ledger.py#L134-L141) (`test_amend_carries_approval_and_blocks_chain_in_memory`) never reloads before attempting a chained amend.
  - [test_ledger.py](file:///tmp/repo/test_ledger.py#L161-L175) (`test_batch_happy_path_and_new_record_rollback`) never tests rollback after an `"op": "resolve"` mutation on an existing record.
  - [test_ledger.py](file:///tmp/repo/test_ledger.py#L49-L52) only tests canonical `"security/policy.py"`, never `./` or `..` paths or `auth/`/`infra/`.
  - [test_ledger.py](file:///tmp/repo/test_ledger.py#L32-L36), [L104-L114](file:///tmp/repo/test_ledger.py#L104-L114), and [L116-L133](file:///tmp/repo/test_ledger.py#L116-L133) omit ambiguous short-SHA prefixes, `reopen_once` + `PendingUnverified`, stale/escalated `resolve_unverified`, bare-string `required_unverified`, and boolean `tier`.

---

## Required-Unverified

1. **Fan-out amends from the same source commit:** [SPEC.md](file:///tmp/repo/SPEC.md#L37) specifies `amend_depth <= 1` and explicitly forbids chained amends on `new_commit_sha`, but does not clarify whether amending the same `old_commit_sha` to two distinct targets (`SHA_A -> SHA_B` and `SHA_A -> SHA_C`) is permitted or forbidden.
2. **State reset when `PendingUnverified` later resolves to `Approved`:** [SPEC.md](file:///tmp/repo/SPEC.md#L29) forbids recording `PendingUnverified` from clearing `reopen_pending`/`revision_rounds`, but does not explicitly state whether clearing the final unverified item via `resolve_unverified` (transitioning to `Approved`) should then reset `revision_rounds` and `reopen_pending`.
3. **Short-SHA acceptance in mutating APIs:** [SPEC.md](file:///tmp/repo/SPEC.md#L49) specifies `>= 7`-char prefixes for `check_merge`/`check_push`, without stating whether `create_request` and `amend(..., new_commit_sha)` must require full 40-char SHAs or may store shorter prefixes.
4. **Repo-escaping `..` paths:** [SPEC.md](file:///tmp/repo/SPEC.md#L14) requires resolving `.` and `..` segments; for paths traversing above repo root (e.g., `"../security/foo.py"`), `posixpath.normpath` retains leading `../`. Clarify whether repo-escaping paths should raise `LedgerError`.

---

## Notes

- Explicit v1 Non-Goals in [SPEC.md](file:///tmp/repo/SPEC.md#L53-L57) (cross-host/multi-process locking, SQL/remote DB backends, cryptographic signing/RBAC) were intentionally excluded per scope discipline.
- Baseline verification: `unittest` passed all 20 existing tests in [test_ledger.py](file:///tmp/repo/test_ledger.py), and every Blocker and Major counterexample above was executed and reproduced against the unmodified code without modifying any workspace files.

Verdict: NEEDS_REVISION

