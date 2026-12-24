## Audit result

`NEEDS_REVISION`: seven spec MUSTs are violated with reproducible gate bypasses or state corruption. Every counterexample below was executed against the code and behaved as described; the existing suite passes 20/20 and catches none of them. No file in the repo was modified; the reproduction script is at `/tmp/audit_poc_w8k/poc.py`, outside the repo.

Setup for all counterexamples: `A`, `B`, `C` are distinct 40-char SHAs, `L = ReviewLedger(path)`.

## Blockers

**B1. Chained amend succeeds after reload (§4.4).**
- Evidence: `storage.py:35` strips every underscore-prefixed key on save; amend depth is stored only as `_amend_depth` (`ledger.py:140`, `ledger.py:365`) and read back with a default of 0 (`policy.py:77`).
- Counterexample: `create_request("rev-1", A, "claude")`; `record_review("rev-1", "codex", "Approved")`; `amend(A, B, "typo", True)`; reload; `amend(B, C, "x", True)` succeeds and `check_merge(C)` returns `True`.
- The persisted amended record has no depth field at all.

**B2. `check_push` honours superseded approvals after reload, and in memory after any rolled-back call (§6).**
- Evidence: `CommitIndex.rebuild` caches any `Approved` record per commit without checking it is the active request (`index.py:25-30`); `check_push` trusts that cache instead of the active review (`ledger.py:402-407`). Every rollback path calls `rebuild` (e.g. `ledger.py:85-87`).
- Reload: rev-1 `Approved` on A; `create_request("rev-2", A, "claude")`; reload gives `check_merge(A) == False` but `check_push(A) == (True, "Push allowed by rev-1")`. Same result if rev-2 is recorded `NeedsRevision`.
- In memory: same setup, then a failing call such as a duplicate `create_request("rev-2", A, "claude")`; `check_push(A)` flips from `False` to `True`.

**B3. `resolve_unverified` accepts non-active reviews and escalated commits (§6).**
- Evidence: `_apply_resolve_one` (`ledger.py:226-241`) has no active-request or escalation check, and line 240 pushes the result into the approval cache.
- Counterexample: rev-1 `Approved` with `required_unverified=["U1"]`; `create_request("rev-2", A, "claude")`; `resolve_unverified("rev-1", "U1", "ev")` returns `Approved`. `check_merge(A)` is `False`, `check_push(A)` is `True` via rev-1.
- Escalated case: after `escalate("rev-1", "dispute")`, `resolve_unverified("rev-1", "U1", "ev")` is accepted instead of raising.

**B4. `record_batch` is not atomic for nested lists (§5).**
- Evidence: `clone_state` copies only one level (`storage.py:22-29`), while resolve mutates the nested lists in place (`ledger.py:235-236`), so the snapshot shares them.
- Counterexample: rev-1 `Approved` with `["U1", "U2"]`; `record_batch([{"op": "resolve", "review_id": "rev-1", "item_id": "U1", "evidence": "fake"}, {"op": "resolve", "review_id": "rev-1", "item_id": "NOPE", "evidence": "x"}])` raises.
- Afterwards memory shows `required_unverified == ["U2"]` and the fake evidence recorded, while disk still has `["U1", "U2"]`.
- A later legitimate `resolve_unverified("rev-1", "U2", "real")` returns `Approved`, both gates pass, and the rolled-back evidence is written to disk.
- Variant: with a single item the record is left `PendingUnverified` with an empty list and cannot be resolved.
- Same root cause: if `save` fails in `create_request`, the rolled-back commit `history` keeps the new id (`ledger.py:81`).

**B5. Protected-path check runs on raw paths, not normalized ones (§2).**
- Evidence: `is_protected_change` only strips whitespace and leading `/` (`policy.py:21-22`); `create_request` feeds it the raw input and stores the result (`ledger.py:55-56`, `ledger.py:76`).
- Counterexample: `create_request("rev-1", A, "claude", changed_paths=["./security/policy.py"])` stores `changed_paths == ["security/policy.py"]` with `protected == False`. Then `record_review("rev-1", "claude", "Approved", tier=1)` succeeds and both gates pass.
- Also bypasses: `src/../security/policy.py`, `/./auth/x.py`, `a/b/../../infra/tf.tf`.

**B6. `PendingUnverified` clears the reopen restriction and resets `revision_rounds` (§3).**
- Evidence: the non-`NeedsRevision` branch unconditionally sets `revision_rounds = 0` and `reopen_pending = False` (`ledger.py:150-152`).
- Counterexample: two `NeedsRevision` rounds (rev-1, rev-2) escalate A; `resolve_escalation(A, "reopen_once", "n")`; rev-3 recorded `Approved` with `["U1"]` leaves `revision_rounds == 0, reopen_pending == False`.
- rev-4 `NeedsRevision` is then accepted without escalation and `create_request("rev-5", ...)` is allowed; only rev-5's rejection escalates. That is the two fresh rounds the spec forbids.

**B7. Ambiguous prefixes resolve to the first match instead of raising (§6).**
- Evidence: `resolve_commit_sha` returns the first `startswith` hit (`index.py:42-44`).
- Counterexample: `X = "abcdef1" + "0"*33` approved, `Y = "abcdef1" + "1"*33` pending. `check_merge("abcdef1")` and `check_push("abcdef1")` both return `True` via X.
- `amend` and `resolve_escalation` use the same resolver.

## Majors

**M1. Boolean `tier` is accepted (§2).**
- Evidence: `isinstance(tier, int)` is true for bools (`policy.py:11`).
- Counterexample: `record_review("rev-1", "claude", "Approved", tier=True)` is stored as tier 1 and passes both gates; `tier=False` is stored as tier 0.

**M2. Bare `str` for `required_unverified` is accepted and split (§6).**
- Evidence: `normalize_unverified` has no type guard (`models.py:50-63`; call site `ledger.py:124`).
- Counterexample: `required_unverified="U1"` yields `["U", "1"]`; `required_unverified=""` yields `[]` and a clean `Approved` that passes merge.
- A dict is also accepted (keys used); an int raises `TypeError`.

**M3. A short SHA can be registered as its own commit, splitting identity and bypassing the escalation block (§3, §6).**
- Evidence: `normalize_sha` accepts any hex string of 7 or more characters (`models.py:24-30`); `create_request` and `amend` use it for registration (`ledger.py:52`, `ledger.py:323`); the exact-match shortcut then prefers it (`index.py:40-41`).
- Counterexample: escalate A with two `NeedsRevision` rounds, so `create_request("rev-3", A, ...)` raises. `create_request("rev-3", A[:7], "claude")` succeeds; record it `Approved`.
- `check_merge(A[:7])` and `check_push(A[:7])` return `True`, while `check_merge(A[:8])` and `check_merge(A)` report `EscalationRequired`.

**M4. `escalate` accepts a stale `review_id`, and `amend` ignores escalation on the source commit (§3, §4, §6).**
- Evidence: `escalate` never compares the id to the active request (`ledger.py:257-268`); `amend` checks only the record, not `old_cstate["escalated"]` (`ledger.py:327-330`).
- Counterexample: rev-1 pending then superseded by rev-2, which is `Approved`; `escalate("rev-1", "x")` puts A in `EscalationRequired`.
- `amend(A, B, "r", True)` still succeeds and B passes both gates.
- `resolve_escalation(A, "reopen_once", "n")` then makes `check_merge(A)` `True` with no new review, while `check_push(A)` is `False` in memory and `True` after reload.

**M5. A `review_id` starting with `_` is dropped on save (§1 persistence).**
- Evidence: `_strip_transient` filters keys at every dict level, including the `requests` and `records` maps keyed by `review_id` (`storage.py:35`).
- Counterexample: `create_request("_r1", A, "claude")`; `record_review("_r1", "codex", "Approved")`. Disk has empty `requests` and `records` but `active_request_id == "_r1"`.
- After reload the approval is gone, and every `create_request` on A raises a raw `KeyError` at `ledger.py:68`.

**M6. `test_ledger.py` does not exercise the clauses that fail.**
- The gate and chained-amend tests are in-memory only (`test_ledger.py:78`, `test_ledger.py:134`); the only reload test is the happy path (`test_ledger.py:177-182`).
- The batch test covers only new-record rollback and asserts only `check_merge` (`test_ledger.py:161-175`).
- There are no tests for B3, B5, B6, B7, M1 or M2.

## Minors

- **Non-`LedgerError` exceptions (§1):** `changed_paths=[None]` raises `AttributeError` (`policy.py:21`), `changed_paths=5` raises `TypeError` (`ledger.py:55`), `verdict=[]` raises `TypeError` (`ledger.py:100`), and `required_unverified=5` raises `TypeError`.
- **`allow_tier0` is a truthiness test:** any truthy non-bool, such as `"no"`, unlocks tier-0 push (`ledger.py:405`).
- **Amend ids use a 12-char SHA prefix:** two targets sharing 12 characters collide with a misleading "Amend already recorded" error (`ledger.py:339-341`). This fails closed.
- **Request status drifts from the spec vocabulary:** a superseded request that was already recorded keeps `Approved` or `NeedsRevision` rather than `Superseded` (`ledger.py:68-69`), and `amend` does not mark the target's previous request at all.

## Required-Unverified

- **Fan-out amends:** after `amend(A, B)`, `amend(A, C)` and `amend(A, D)` also succeed and pass merge. "At most 1 amend per approved review" forbids this on a plain reading, but the parenthetical `amend_depth <= 1` permits it.
- **Amend onto a target with its own review history:** with B at `NeedsRevision`, `amend(A, B, ...)` makes B `Approved` and resets its `revision_rounds` (`ledger.py:369-370`). The spec does not define the target-state preconditions.
- **Clean `Approved` after `reopen_once`:** it clears the restriction through the same branch as B6. The spec names only `PendingUnverified`.
- **`PendingUnverified` outside a reopen:** it also resets `revision_rounds` between two `NeedsRevision` rounds; whether that breaks "consecutive" is unstated.
- **Protected-prefix edge cases (not executed, read from code):** `Security/x` (case) and `../security/x` (escapes the repo root) are treated as unprotected. The spec does not address either.
- **Unknown commit refs:** both gates raise `LedgerError` rather than returning `(False, …)`. The spec is silent.
- **Extra rejections not in the spec:** a `PendingUnverified` verdict with no items (`ledger.py:125-126`), and `accept_current` with no recorded active review (`ledger.py:298-299`).

## Notes

- **Conforming on inspection:**
  - provider normalization and empty rejection;
  - duplicate and stale `review_id` rejection in `record_review`;
  - tier-2 independence and strict `independent_session` at tier 1;
  - strict `verified_cmd_ok is True` and non-empty amend reason;
  - amend rejection of `self_audit` and `human_override`;
  - `check_merge` using only the active review;
  - temp-file plus `os.replace` persistence.
- **Left out under §7 non-goals:** no file locking, no tamper detection, and no deep schema or version validation in `JsonStore.load` (`storage.py:47-60`).
- **Shared root causes:**
  - B2, B3 and the gate asymmetry in M4 come from `check_push` reading a per-commit approval cache while `check_merge` reads the active request.
  - B1 and M5 come from the same underscore-stripping line.

Verdict: NEEDS_REVISION
